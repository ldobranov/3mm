"""Destination-restricted HTTP and notification broker for supervised applications."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import UTC, datetime
from dataclasses import dataclass
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.db.module import (
    ApplicationConnectorAttempt,
    ApplicationConnectorBinding,
    ApplicationExtensionInstallation,
    ApplicationSecretReference,
    ModulePackage,
)
from backend.applications.runtime.gateway import (
    ApplicationGatewayError,
    load_application_definition,
)
from backend.applications.connectors.secrets import (
    ApplicationSecretError,
    decrypt_secret_reference,
)
from backend.applications.authority.metadata import (
    ApplicationAuthoritySnapshot,
    AuthorityMutation,
    read_application_authority,
    read_connector_authority,
)


class ApplicationConnectorError(RuntimeError):
    pass


SAFE_REQUEST_HEADERS = {
    "accept",
    "content-type",
    "if-match",
    "if-none-match",
    "if-modified-since",
    "x-correlation-id",
}
MUTATION_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
REQUEST_ID_PATTERN = re.compile(r"^connector_[0-9a-f]{32}$")


def validate_destination_origin(origin: str, allowed_schemes: tuple[str, ...]) -> str:
    parsed = urlsplit(origin.strip())
    if (
        parsed.scheme not in allowed_schemes
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ApplicationConnectorError("Connector destination must be an allowed plain origin")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ApplicationConnectorError("Connector destination port is invalid") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ApplicationConnectorError("Connector destination port is invalid")
    host = parsed.hostname.lower()
    if parsed.scheme in {"smtp+starttls", "smtps"}:
        if (not port or len(host) > 253 or any(not re.fullmatch(
                r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split("."))
                or origin != f"{parsed.scheme}://{host}:{port}"):
            raise ApplicationConnectorError("SMTP requires a canonical host and explicit port")
    rendered_host = f"[{host}]" if ":" in host else host
    return f"{parsed.scheme}://{rendered_host}{f':{port}' if port else ''}"


def _connector_definition(
    db: Session,
    installation: ApplicationExtensionInstallation,
    connector_id: str,
    prepared_definition=None,
):
    package = db.get(ModulePackage, installation.module_package_id)
    if package is None:
        raise ApplicationConnectorError("Active application package is unavailable")
    try:
        definition = prepared_definition if prepared_definition is not None else load_application_definition(package)
    except ApplicationGatewayError as exc:
        raise ApplicationConnectorError(str(exc)) from exc
    connector = next(
        (item for item in definition.connectors if item.connector_id == connector_id),
        None,
    )
    if connector is None:
        raise ApplicationConnectorError("Application connector is not declared")
    return connector


@dataclass(frozen=True)
class ConnectorBindingPlan:
    application: ApplicationAuthoritySnapshot
    package_state: tuple
    connector_id: str
    authentication: str
    destination_origin: str
    secret_ref: str | None


def _package_state(installation, package):
    return (
        installation.module_package_id, installation.active_version,
        installation.status, installation.enabled,
        package.module_id, package.version, package.sha256,
    )


def prepare_application_connector_binding(
    db: Session,
    installation: ApplicationExtensionInstallation,
    connector_id: str,
    destination_origin: str,
    secret_ref: str | None,
) -> ConnectorBindingPlan:
    """Read/validate immutable package bytes before acquiring the write guard."""
    installation = db.get(ApplicationExtensionInstallation, installation.id, populate_existing=True)
    if installation is None:
        raise ApplicationConnectorError("Application extension is unavailable")
    application = read_application_authority(db, installation.id)
    package = db.get(ModulePackage, installation.module_package_id, populate_existing=True)
    connector = _connector_definition(db, installation, connector_id)
    origin = validate_destination_origin(destination_origin, connector.allowed_schemes)
    return ConnectorBindingPlan(
        application, _package_state(installation, package), connector_id,
        connector.authentication, origin, secret_ref,
    )


def bind_application_connector(
    db: Session, plan: ConnectorBindingPlan, *, authority: AuthorityMutation
) -> ApplicationConnectorBinding:
    """Apply a prepared binding atomically; caller owns commit and audit."""
    authority.require_session(db)
    authority.lock_application(plan.application)
    installation = db.get(ApplicationExtensionInstallation, plan.application.installation_id, populate_existing=True)
    package = db.get(ModulePackage, installation.module_package_id, populate_existing=True)
    if package is None or _package_state(installation, package) != plan.package_state:
        authority.reject()
    secret = None
    if plan.authentication != "none":
        secret = db.scalar(
            select(ApplicationSecretReference).where(
                ApplicationSecretReference.application_installation_id == installation.id,
                ApplicationSecretReference.secret_ref == plan.secret_ref,
                ApplicationSecretReference.revoked_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        if secret is None or secret.credential_kind != plan.authentication:
            raise ApplicationConnectorError("Connector credential is unavailable or incompatible")
        if plan.authentication == "smtp" and decrypt_secret_reference(secret)["origin"] != plan.destination_origin:
            raise ApplicationConnectorError("SMTP credential belongs to a different server")
    elif plan.secret_ref is not None:
        raise ApplicationConnectorError("Unauthenticated connector cannot use a credential")
    binding = db.scalar(
        select(ApplicationConnectorBinding).where(
            ApplicationConnectorBinding.application_installation_id == installation.id,
            ApplicationConnectorBinding.connector_id == plan.connector_id,
        )
        .execution_options(populate_existing=True)
    )
    secret_id = secret.id if secret is not None else None
    if binding is None:
        binding = ApplicationConnectorBinding(
            application_installation_id=installation.id,
            connector_id=plan.connector_id,
            destination_origin=plan.destination_origin,
            secret_reference_id=secret_id,
            enabled=True,
        )
        db.add(binding)
        authority.advance_application_epoch(plan.application)
    elif (binding.destination_origin, binding.secret_reference_id, binding.enabled) != (
        plan.destination_origin, secret_id, True
    ):
        current = read_connector_authority(db, installation_id=installation.id, binding_id=binding.id)
        authority.advance_connector_revision(current)
        # Metadata UPDATE bypasses the ORM cache; do not write its old revision back.
        binding.destination_origin = plan.destination_origin
        binding.secret_reference_id = secret_id
        binding.enabled = True
        db.expire(binding, ["authority_revision"])
    db.flush()
    return binding


def prepare_connector_request(
    db: Session,
    installation: ApplicationExtensionInstallation,
    *,
    connector_id: str,
    request_id: str,
    method: str,
    path: str,
    headers: dict[str, str],
    body: bytes,
    idempotency_key: str | None,
    dispatch_metadata: dict | None = None,
) -> dict[str, object]:
    if not REQUEST_ID_PATTERN.fullmatch(request_id):
        raise ApplicationConnectorError("Connector request identity is invalid")
    existing = db.scalar(
        select(ApplicationConnectorAttempt).where(
            ApplicationConnectorAttempt.request_id == request_id
        )
    )
    if existing is not None:
        if existing.application_installation_id != installation.id:
            raise ApplicationConnectorError("Connector request identity is already in use")
        if existing.outcome == "in_progress" and existing.dispatch_metadata:
            from backend.applications.connectors.transport import expired, failure
            if expired(existing.dispatch_metadata):
                record_connector_outcome(db, existing, failure(existing.method, "execution_unconfirmed"))
                db.refresh(existing)
        return {
            "outcome": existing.outcome,
            "http_status": existing.http_status,
            "error_category": existing.error_category,
            "duplicate": True,
            "body_base64": "",
            "headers": {},
        }
    from backend.applications.authority.management import effect_admission
    try:
        with effect_admission(db, installation.id, 'connector:' + connector_id) as release:
            return _prepare_connector_request(db, installation, connector_id=connector_id,
                request_id=request_id, method=method, path=path, headers=headers,
                body=body, idempotency_key=idempotency_key, dispatch_metadata=dispatch_metadata,
                release_authority=release)
    except ValueError:
        raise ApplicationConnectorError('Application resource grant is unavailable or stale') from None


def _mail_message(body):
    from backend.applications.authority.context import _unique_object
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        if (not isinstance(data, dict) or set(data) != {"subject", "text"}
                or not all(isinstance(v, str) and v.strip() for v in data.values())
                or len(data["subject"]) > 180 or not data["subject"].isprintable()
                or "\0" in data["text"] or len(data["text"].encode()) > 16384):
            raise ValueError()
        return data
    except (ValueError, RecursionError):
        raise ApplicationConnectorError("Invalid notification message") from None


def _prepare_connector_request(db, installation, *, connector_id, request_id, method,
        path, headers, body, idempotency_key, dispatch_metadata, release_authority):
    if not installation.enabled or installation.status != "active":
        raise ApplicationConnectorError("Application extension is not active")
    connector = _connector_definition(db, installation, connector_id, release_authority.definition)
    binding = db.scalar(
        select(ApplicationConnectorBinding).where(
            ApplicationConnectorBinding.application_installation_id == installation.id,
            ApplicationConnectorBinding.connector_id == connector_id,
            ApplicationConnectorBinding.enabled.is_(True),
        )
    )
    if binding is None:
        raise ApplicationConnectorError("Application connector is not configured")
    origin = validate_destination_origin(binding.destination_origin, connector.allowed_schemes)
    normalized_method = method.upper()
    if normalized_method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise ApplicationConnectorError("Connector method is not allowed")
    is_mutation = normalized_method in MUTATION_METHODS
    if is_mutation and not connector.supports_mutations:
        raise ApplicationConnectorError("Connector does not allow mutations")
    if is_mutation and not idempotency_key:
        raise ApplicationConnectorError("Connector mutations require an idempotency key")
    if (
        len(path) > 2048
        or not path.startswith(connector.path_prefix)
        or "?" in path
        or "#" in path
    ):
        raise ApplicationConnectorError("Connector path is outside its declared prefix")
    if ".." in path.split("/") or not path.startswith("/"):
        raise ApplicationConnectorError("Connector path is unsafe")
    if installation.authority_mode != 'compatibility' and (
            any(c in path for c in ('%', '\\', '//')) or any(c.isspace() or ord(c) < 32 for c in path)):
        raise ApplicationConnectorError("Connector path is unsafe")
    if len(body) > connector.max_request_bytes:
        raise ApplicationConnectorError("Connector request is too large")
    if idempotency_key is not None and len(idempotency_key) > 256:
        raise ApplicationConnectorError("Connector idempotency key is too long")
    if len(headers) > 32:
        raise ApplicationConnectorError("Connector request has too many headers")
    normalized_headers: dict[str, str] = {}
    for key, value in headers.items():
        if key.lower() not in SAFE_REQUEST_HEADERS or not isinstance(value, str) or len(value) > 1024:
            raise ApplicationConnectorError("Connector request header is not allowed")
        normalized_headers[key] = value
    mail = None
    if connector.authentication == "smtp":
        if (release_authority.compatibility or normalized_method != "POST" or path != "/send"
                or headers or len(body) > 32768 or idempotency_key != request_id):
            raise ApplicationConnectorError("SMTP requires one reviewed send with a stable request identity")
        mail = _mail_message(body)
    if connector.authentication != "none":
        secret = db.get(ApplicationSecretReference, binding.secret_reference_id)
        if (secret is None or secret.application_installation_id != installation.id
                or secret.credential_kind != connector.authentication):
            raise ApplicationConnectorError("Connector credential is unavailable")
        try:
            credential = decrypt_secret_reference(secret)
        except ApplicationSecretError as exc:
            raise ApplicationConnectorError(str(exc)) from exc
        if mail is not None:
            if credential["origin"] != origin:
                raise ApplicationConnectorError("SMTP credential belongs to a different server")
            mail.update(credential)
        elif connector.authentication == "basic":
            normalized_headers["Authorization"] = "Basic " + base64.b64encode(
                (credential["username"] + ":" + credential["password"]).encode()).decode("ascii")
        elif connector.authentication == "bearer":
            normalized_headers["Authorization"] = f"Bearer {credential['token']}"
        else:
            normalized_headers[credential["header"]] = credential["value"]
    if idempotency_key:
        normalized_headers["Idempotency-Key"] = idempotency_key
    from backend.applications.authority.management import lock_compatibility_admission
    lock_compatibility_admission(db, installation, required=release_authority.compatibility)
    if dispatch_metadata is not None:
        dispatch_metadata.update(max_response_bytes=min(connector.max_response_bytes, 4 * 1024 * 1024),
            binding_id=binding.id, binding_revision=binding.authority_revision)
    attempt = ApplicationConnectorAttempt(
        request_id=request_id,
        application_installation_id=installation.id,
        connector_id=connector_id,
        method=normalized_method,
        path_hash=hashlib.sha256(path.encode("utf-8")).hexdigest(),
        outcome="in_progress",
        dispatch_metadata=dispatch_metadata,
    )
    db.add(attempt)
    db.commit()
    release_authority()  # Never hold key/guard locks over external HTTP I/O.
    if mail is not None:
        return {"attempt_id": attempt.id, "method": "POST", "smtp": mail,
                "timeout_seconds": connector.timeout_seconds}
    return {"attempt_id": attempt.id, "method": normalized_method,
        "url": f"{origin}{path}", "headers": normalized_headers,
        "body_base64": base64.b64encode(body).decode("ascii"),
        "timeout_seconds": connector.timeout_seconds,
        "max_response_bytes": min(connector.max_response_bytes, 4 * 1024 * 1024)}


def connector_outcome(attempt, *, duplicate):
    return {"outcome": attempt.outcome, "http_status": attempt.http_status,
        "error_category": attempt.error_category, "duplicate": duplicate,
        "body_base64": "", "headers": {}}


def record_connector_outcome(db, attempt, result):
    """Result bookkeeping only; never reacquires permission to send HTTP."""
    changed = db.execute(update(ApplicationConnectorAttempt).where(
        ApplicationConnectorAttempt.id == attempt.id,
        ApplicationConnectorAttempt.outcome == "in_progress",
    ).values(outcome=result["outcome"], http_status=result["http_status"],
        error_category=result["error_category"], completed_at=datetime.now(UTC)))
    if changed.rowcount != 1:
        db.rollback(); db.refresh(attempt)
        return connector_outcome(attempt, duplicate=True)
    binding = db.scalar(select(ApplicationConnectorBinding).where(
        ApplicationConnectorBinding.application_installation_id == attempt.application_installation_id,
        ApplicationConnectorBinding.connector_id == attempt.connector_id))
    metadata = attempt.dispatch_metadata or {}
    if binding is not None and (not metadata or (metadata.get("binding_id") == binding.id
            and metadata.get("binding_revision") == binding.authority_revision)):
        binding.last_outcome = result["outcome"]
        binding.last_http_status = result["http_status"]
        binding.last_error_category = result["error_category"]
        binding.last_checked_at = datetime.now(UTC)
    db.commit()
    return {**result, "duplicate": False}
