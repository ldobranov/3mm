"""Optional source ingress: route a recipient to one pinned producer's internal query."""
import base64
import binascii
import hashlib
import re
import threading

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from backend.artifacts import review_sources as r
from backend.applications.management.api import ApplicationOperationRequest, _invoke_http
from backend.storage.sessions import get_db

router = APIRouter()
incoming = threading.BoundedSemaphore(2)
CHUNK = 48 * 1024


def binding(request):
    token = request.headers.get('authorization', '')
    if request.url.scheme != 'https' or not re.fullmatch('Bearer [0-9a-f]{64}', token):
        raise r.refused(403, 'Offer access unavailable.')
    key = hashlib.sha256(token[7:].encode('ascii')).hexdigest()
    result = r.policy().recipients.get(key)
    if result is None:
        raise r.refused(403, 'Offer access unavailable.')
    return result


async def read_part(db, owner, still_allowed, offer_id, offset, limit):
    def guard(installation, package, op):
        still_allowed()
        if (installation.instance_id != owner.instance_id or package.sha256 != owner.artifact_sha256
                or not installation.enabled or installation.status != 'active'
                or installation.authority_mode != 'enforced' or op.required_permission is not None
                or op.kind != 'query' or set(op.audiences) != {'internal'}):
            raise r.refused(403, 'Offer producer is unavailable.')
    payload = dict(recipient=owner.recipient, offer_id=offer_id, offset=offset, limit=limit)
    return await _invoke_http(db, owner.module_id, 'package_offer_read',
                              ApplicationOperationRequest(payload=payload), 'internal', offer_guard=guard)


@router.get(r.OFFER_PATH + '{offer_id}')
async def deliver(offer_id: r.OfferId, request: Request, db=Depends(get_db)):
    owner = binding(request)
    mime = request.headers.get('accept')
    if mime not in ('application/json', 'application/zip'):
        raise r.refused(406, 'Select offer metadata or archive.')

    def current():
        if binding(request) != owner:
            raise r.refused(403, 'Offer access changed.')

    async def part(offset, limit):
        current()
        result = await read_part(db, owner, current, offer_id, offset, limit)
        if result == {'available': False}:
            raise r.refused(404, 'No current offer for this recipient.')
        if not isinstance(result, dict) or result.keys() != {'identity', 'data'}:
            raise ValueError()
        identity = r.PackageIdentity.model_validate(result['identity'])
        value = result['data']
        if not isinstance(value, str) or len(value) != 4*((limit+2)//3):
            raise ValueError()
        data = base64.b64decode(value, validate=True)
        if len(data) != limit:
            raise ValueError()
        return identity, data

    with r.slot(incoming):
        try:
            with anyio.fail_after(18):
                identity, _ = await part(0, 0)
                if mime == 'application/json':
                    current()
                    return JSONResponse(identity.model_dump(), headers=r.NO_STORE)
                content = bytearray()
                while len(content) < identity.size_bytes:
                    observed, data = await part(len(content), min(CHUNK, identity.size_bytes - len(content)))
                    if observed != identity:
                        raise r.refused(409, 'Offer changed.')
                    content.extend(data)
                r.verify_bytes(content, identity)
                current()
                return Response(bytes(content), media_type=mime, headers=r.NO_STORE)
        except (ValueError, binascii.Error, TimeoutError):
            raise r.refused(502, 'Package producer could not deliver a valid response.') from None
        except HTTPException as exc:
            raise r.refused(exc.status_code, 'Offer unavailable from configured producer.') from None
