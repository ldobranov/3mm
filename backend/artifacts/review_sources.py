"""Receiver of recipient-scoped exact package offers. No source catalog or grants."""
import hashlib
import hmac
import json
import os
import re
import ssl
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import anyio
import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from backend.artifacts.packages import MAX_PACKAGE_BYTES
from packages.protocol.module_manifest import MODULE_ID_PATTERN, SEMVER_PATTERN

SourceId = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')]
OfferId = Annotated[str, Field(pattern=r'^[A-Za-z0-9_-]{1,96}$')]
Sha = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
NO_STORE = {'Cache-Control': 'no-store'}
OFFER_PATH = '/api/v1/package-offers/'
outgoing = threading.BoundedSemaphore(2)


def refused(status, detail):
    return HTTPException(status, detail, headers=NO_STORE)


@contextmanager
def slot(pool):
    if not pool.acquire(blocking=False):
        raise refused(503, 'Package review is busy; nothing was installed.')
    try:
        yield
    finally:
        pool.release()


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class PackageIdentity(Strict):
    module_id: Annotated[str, Field(pattern=MODULE_ID_PATTERN, max_length=128)]
    version: Annotated[str, Field(pattern=SEMVER_PATTERN, max_length=80)]
    sha256: Sha
    size_bytes: Annotated[int, Field(ge=1, le=MAX_PACKAGE_BYTES)]


class RegistrationRequest(Strict):
    selected: PackageIdentity
    review_receipt: Annotated[str, Field(pattern=r'^[0-9]{10}\.[0-9a-f]{64}$')]


def receipt(alias, source, offer_id, selected, claims, expires=None):
    """Receipt for an exact inspection, not a login token or install permission."""
    from backend.accounts.tokens import SECRET_KEY
    expires = int(time.time()) + 600 if expires is None else expires
    fields = [expires, alias, source.origin, source.ca_file, source.token.get_secret_value(),
              offer_id, selected.model_dump(), str(claims.get('sub') or claims['user_id']), claims.get('sid'), claims.get('token_version', 0)]
    key = hmac.digest(SECRET_KEY.encode(), b'3mm.package-registration.review.v1', 'sha256')
    mac = hmac.digest(key, json.dumps(fields, separators=(',', ':'), sort_keys=True).encode(), 'sha256')
    return f'{expires}.{mac.hex()}'


def check_receipt(value, alias, source, offer_id, selected, claims):
    expires = int(value.split('.')[0])
    if expires <= time.time() or not hmac.compare_digest(value, receipt(alias, source, offer_id, selected, claims, expires)):
        raise refused(409, 'Review this exact package again before adding it.')


class Source(Strict):
    origin: str
    token: SecretStr
    ca_file: str | None = None

    @field_validator('ca_file')
    @classmethod
    def absolute_ca(cls, value):
        if value is not None and not Path(value).is_absolute():
            raise ValueError('Expected absolute CA path')
        return value

    @field_validator('origin')
    @classmethod
    def https_origin(cls, value):
        if not re.fullmatch(r'https://(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?', value) or urlsplit(value).port == 0:
            raise ValueError('Expected HTTPS origin')
        return value

    @field_validator('token')
    @classmethod
    def token_format(cls, value):
        if not re.fullmatch('[0-9a-f]{64}', value.get_secret_value()):
            raise ValueError('Expected 32-byte hex credential')
        return value


class Recipient(Strict):
    recipient: SourceId
    module_id: Annotated[str, Field(pattern=MODULE_ID_PATTERN, max_length=128)]
    instance_id: Annotated[str, Field(pattern=r'^[a-zA-Z0-9_-]{1,128}$')]
    artifact_sha256: Sha


class Policy(Strict):
    sources: Annotated[dict[SourceId, Source], Field(max_length=32)] = Field(default_factory=dict)
    recipients: Annotated[dict[Sha, Recipient], Field(max_length=64)] = Field(default_factory=dict)


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate field')
        result[key] = value
    return result


def read_bounded(path, limit):
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file():
        raise ValueError('Unsafe file')
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Too large')
    return data


def policy():
    name = os.environ.get('THREE_MM_PACKAGE_REVIEW_CONFIG')
    if not name:
        return Policy()
    try:
        return Policy.model_validate(json.loads(read_bounded(Path(name), 128 * 1024), object_pairs_hook=unique))
    except (OSError, ValueError, RuntimeError):
        raise refused(503, 'Package review configuration is unavailable.') from None


def source_for(alias):
    source = policy().sources.get(alias)
    if not source:
        raise refused(404, 'Package source is not configured.')
    return source


def verify_bytes(data, selected):
    if len(data) != selected.size_bytes or hashlib.sha256(data).hexdigest() != selected.sha256:
        raise refused(409, 'Package bytes do not match the selected offer.')


async def fetch(source, offer_id, mime, limit):
    try:
        ctx = ssl.create_default_context(cafile=source.ca_file)
        async with httpx.AsyncClient(verify=ctx, trust_env=False, follow_redirects=False, timeout=6) as client:
            with anyio.fail_after(20):
                async with client.stream('GET', source.origin + OFFER_PATH + offer_id, headers={
                    'Authorization': 'Bearer ' + source.token.get_secret_value(),
                    'Accept-Encoding': 'identity', 'Accept': mime,
                }) as reply:
                    if reply.status_code in (401, 403, 404, 410):
                        raise refused(403, 'Source did not authorize this offer for this installation.')
                    if reply.status_code == 409:
                        raise refused(409, 'Source could not verify the selected offer.')
                    if (reply.status_code != 200 or reply.headers.get('content-type', '').split(';')[0] != mime
                            or reply.headers.get('content-encoding', 'identity') != 'identity'):
                        raise refused(502, 'Source did not deliver the requested content.')
                    size = reply.headers.get('content-length')
                    if size is not None and (not re.fullmatch('[0-9]{1,10}', size) or int(size) > limit):
                        raise refused(409, 'Source response exceeds the review limit.')
                    data = bytearray()
                    async for part in reply.aiter_raw(65536):
                        if len(data) + len(part) > limit:
                            raise refused(409, 'Source response exceeds the review limit.')
                        data.extend(part)
                    return bytes(data)
    except (httpx.HTTPError, OSError, TimeoutError, ValueError):
        raise refused(502, 'Secure package source transfer did not complete.') from None


async def confirm(source, offer_id, selected):
    data = await fetch(source, offer_id, 'application/json', 2048)
    try:
        actual = PackageIdentity.model_validate(json.loads(data, object_pairs_hook=unique))
    except (ValueError, RecursionError):
        raise refused(502, 'Invalid offer metadata.') from None
    if actual != selected:
        raise refused(409, 'Package offer changed. Nothing was installed.')
