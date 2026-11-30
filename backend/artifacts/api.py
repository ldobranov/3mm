"""Validated module catalog and per-device lifecycle API."""
import hashlib
import json
import os
import re
import secrets
import shutil
import zipfile
import zlib
from pathlib import Path
from typing import Literal
from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, computed_field
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from backend.config import get_settings
from backend.db.device import Device
from backend.db.device import DeviceCommand
from backend.db.module import (
    ApplicationExtensionInstallation,
    ModuleInstallation,
    ModulePackage,
)
from backend.db.module_reference import ModulePackageRetainedReference
from backend.db.user import User
from backend.devices.modules import lifecycle as module_management
from backend.devices.modules.lifecycle import InstallationResponse
from backend.artifacts.packages import MAX_PACKAGE_BYTES, ModulePackageError, validate_module_package
from backend.artifacts.inspection import PackageInspectionResponse, describe_module_package
from backend.artifacts import review_sources as review
from backend.artifacts.admission import catalog_refusal as _catalog_refusal, package_store_slot as _package_store_slot
from backend.applications.authority.inspection import (
    AuthorityInspectionBaseline,
    inspect_application_authority,
)
from backend.version import core_version
from backend.artifacts.compiled_ui import (
    CompiledUiBuildError,
    CompiledUiProcessError,
    compile_ui_package,
    compiled_artifacts_dir,
    load_compiled_ui_artifact,
    application_ui_artifact,
)
from backend.applications.authority.access import (
    application_permission_ids,
    can_access_application_route,
    resolve_application_principal,
)
from backend.accounts.dependencies import require_admin, require_user
from backend.storage.sessions import get_db
from packages.protocol.module_manifest import MODULE_ID_PATTERN, SEMVER_PATTERN
from backend.appearance.api import router as theme_extensions_router
from packages.protocol import ModuleManifestV2
from packages.protocol.hardware_profiles import (
    AgentModuleInstallRequest, AgentHardwareProfileV1, hardware_profile, HARDWARE_PROFILE_FEATURE,
)
from backend.devices.features.service import read_runtime_features
from backend.devices.modules.templates import provider_templates, prepare_provider

router=APIRouter(prefix="/api/v1/modules",tags=["modules"])
router.include_router(theme_extensions_router)

class PackageResponse(BaseModel):
    module_id:str; version:str; sha256:str; size_bytes:int; manifest:dict; registrations:list[dict]
    has_connector_settings: bool = False
    has_kiosk_interface: bool = False
    model_config=ConfigDict(from_attributes=True)

    @computed_field
    @property
    def hardware_profile(self) -> AgentHardwareProfileV1 | None:
        try:
            return hardware_profile(ModuleManifestV2.model_validate(self.manifest))
        except ValueError:
            return None  # One invalid optional package must not hide administration.



def _validated_compiled_package(package: ModulePackage):
    try:
        blob = Path(package.file_path).read_bytes()
        validated = validate_module_package(blob)
    except ModulePackageError as exc:
        raise HTTPException(409, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(409, "compiled UI package is no longer valid") from exc
    if validated.sha256 != package.sha256 or validated.compiled_ui is None:
        raise HTTPException(409, "compiled UI package identity is invalid")
    return validated


def _compiled_catalog_item(
    package: ModulePackage,
    db: Session,
    authorization: str | None,
) -> dict | None:
    validated = _validated_compiled_package(package)
    application = validated.application_extension
    if application is None:
        try:
            artifact = load_compiled_ui_artifact(validated)
        except CompiledUiBuildError as exc:
            raise HTTPException(409, str(exc)) from exc
    base = f"/api/v1/modules/compiled-ui/assets/{package.module_id}/{package.version}/{package.sha256}"
    entrypoints = []
    route_policies = (
        {item.entrypoint_id: item for item in application.routes}
        if application is not None
        else {}
    )
    principal = resolve_application_principal(authorization, db)
    installation = None
    permission_ids: frozenset[str] = frozenset()
    if application is not None:
        installation = db.scalar(
            select(ApplicationExtensionInstallation).where(
                ApplicationExtensionInstallation.module_package_id == package.id,
                ApplicationExtensionInstallation.enabled.is_(True),
                ApplicationExtensionInstallation.status == "active",
            )
        )
        if installation is None:
            return None
        try:
            artifact = application_ui_artifact(db, installation, validated)
        except CompiledUiBuildError:
            return None  # One unreviewed application must not hide unrelated UI.
        if principal.kind == "user" and principal.user_id is not None:
            permission_ids = application_permission_ids(
                db,
                installation.id,
                principal.user_id,
            )
    if artifact.built_ui_sha256:
        base += f'/build/{artifact.built_ui_sha256}'
    for entrypoint in validated.compiled_ui.entrypoints:
        policy = route_policies.get(entrypoint.entrypoint_id)
        if application is not None:
            if policy is None or not can_access_application_route(
                policy,
                principal,
                module_id=application.module_id,
                permission_ids=permission_ids,
            ):
                continue
        entrypoints.append(
            {
                **entrypoint.model_dump(mode="json"),
                "asset_url": f"{base}/{artifact.entrypoints[entrypoint.entrypoint_id]}",
                **(
                    {
                        "application_audience": policy.audience,
                        "required_permissions": list(policy.required_permissions),
                        "navigation": policy.navigation,
                        "menu_order": policy.order,
                    }
                    if policy is not None
                    else {}
                ),
            }
        )
    if application is not None and not entrypoints:
        return None
    return {
        "module_id": package.module_id,
        "name": package.manifest.get("name") or package.module_id,
        "version": package.version,
        "source_sha256": package.sha256,
        **({'built_ui_sha256': artifact.built_ui_sha256} if artifact.built_ui_sha256 else {}),
        "styles": [f"{base}/{path}" for path in artifact.styles],
        "entrypoints": entrypoints,
    }


def _application_package_is_active(package: ModulePackage, db: Session) -> bool:
    if (package.manifest.get("entrypoints") or {}).get("core") != "application-extension.json":
        return True
    return db.scalar(
        select(ApplicationExtensionInstallation.id).where(
            ApplicationExtensionInstallation.module_package_id == package.id,
            ApplicationExtensionInstallation.enabled.is_(True),
            ApplicationExtensionInstallation.status == "active",
        )
    ) is not None


@router.post(
    "/packages/inspect",
    response_model=PackageInspectionResponse,
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/zip": {"schema": {"type": "string", "format": "binary"}}
    }}},
)
async def inspect_package(
    request: Request,
    response: Response,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    include_authority_review: bool = False,
):
    """Bounded in-memory ZIP review; deliberately not the multipart upload path."""
    response.headers["Cache-Control"] = "no-store"
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type not in {"application/zip", "application/octet-stream"}:
        raise HTTPException(415, "Send a manifest-v2 ZIP as the raw request body")
    length = request.headers.get("content-length")
    normalized_length = length.lstrip("0") if length else ""
    if length and length.isdecimal() and (
        len(normalized_length) > 8 or int(normalized_length or "0") > MAX_PACKAGE_BYTES
    ):
        raise HTTPException(413, "module package exceeds the 10 MiB size limit")
    blob = bytearray()
    async for chunk in request.stream():
        if len(blob) + len(chunk) > MAX_PACKAGE_BYTES:
            raise HTTPException(413, "module package exceeds the 10 MiB size limit")
        blob.extend(chunk)
    return await _inspect_package_bytes(bytes(blob), db, include_authority_review)


def _validate_inspection(blob, selected=None):
    version = core_version()
    try:
        validated = validate_module_package(blob, core_version=version)
    except (ModulePackageError, zipfile.BadZipFile, zlib.error, RuntimeError,
            NotImplementedError, RecursionError, UnicodeError) as exc:
        raise HTTPException(422, f"Package inspection failed (manifest v2 required): {str(exc)[:1000]}") from exc
    if selected is not None and (validated.manifest.module_id, validated.manifest.version, validated.sha256) != (
            selected.module_id, selected.version, selected.sha256):
        raise review.refused(409, 'Package manifest does not match the selected offer.')
    return validated


async def _inspect_package_bytes(blob, db, include_authority_review, selected=None):
    validated = await run_in_threadpool(_validate_inspection, blob, selected)
    # Even a caller's pending ORM state must not be flushed by this read operation.
    with db.no_autoflush:
        existing_sha256 = db.scalar(select(ModulePackage.sha256).where(
            ModulePackage.module_id == validated.manifest.module_id,
            ModulePackage.version == validated.manifest.version,
        ))
    if selected is not None and existing_sha256 not in (None, selected.sha256):
        raise review.refused(409, 'A different package already has this ID and version.')
    result = describe_module_package(
        validated, core_version=core_version(), existing_sha256=existing_sha256,
    )
    if include_authority_review:
        baseline = None
        if validated.application_extension is not None:
            # Only the actual installation pointer selects the old artifact; never
            # a caller ID, uploaded version, or lexicographically newest catalog row.
            with db.no_autoflush:
                row = db.execute(select(
                    ModulePackage.module_id, ModulePackage.version, ModulePackage.sha256,
                    ApplicationExtensionInstallation.active_version,
                    ApplicationExtensionInstallation.status,
                    ApplicationExtensionInstallation.configuration,
                ).select_from(ApplicationExtensionInstallation).outerjoin(
                    ModulePackage,
                    ModulePackage.id == ApplicationExtensionInstallation.module_package_id,
                ).where(
                    ApplicationExtensionInstallation.module_id == validated.manifest.module_id,
                )).one_or_none()
                if row is not None:
                    baseline = AuthorityInspectionBaseline(*row)
        result.authority_review = await run_in_threadpool(
            inspect_application_authority, validated, baseline=baseline,
            uploads_root=get_settings().backend.uploads_dir, core_version=core_version(),
        )
    return result


@router.get('/proposal-sources/{source_id}')
def proposal_source(source_id: review.SourceId, response: Response, _admin: User = Depends(require_admin)):
    review.source_for(source_id)
    response.headers.update(review.NO_STORE)
    return {'proposal_version': 1, 'source': source_id}


def _recheck_review(alias, source, request, db):
    if review.source_for(alias) != source:
        raise review.refused(409, 'Package source changed during review.')
    db.rollback()
    claims = require_user(request.headers.get('Authorization'), db)
    require_admin(claims, db)
    return claims


@router.post('/proposal-sources/{source_id}/{offer_id}/inspect', response_model=PackageInspectionResponse)
async def inspect_source_offer(source_id: review.SourceId, offer_id: review.OfferId, selected: review.PackageIdentity,
                                 request: Request, response: Response,
                                 _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    response.headers.update(review.NO_STORE)
    with review.slot(review.outgoing):
        source = review.source_for(source_id)
        blob = await _read_offer(source, offer_id, selected, db)
        result = await _inspect_package_bytes(blob, db, True, selected)
        db.rollback()
        await review.confirm(source, offer_id, selected)
        claims = _recheck_review(source_id, source, request, db)
        # Standalone UI has no inactive lifecycle: registration would publish routes.
        if result.package_kind != 'compiled_ui':
            response.headers['X-3mm-Package-Review'] = review.receipt(source_id, source, offer_id, selected, claims)
        return result


async def _read_offer(source, offer_id, selected, db):
    existing = db.scalar(select(ModulePackage.sha256).where(
        ModulePackage.module_id == selected.module_id, ModulePackage.version == selected.version))
    db.rollback()
    await review.confirm(source, offer_id, selected)
    if existing is not None:
        if existing != selected.sha256:
            raise review.refused(409, 'A different package already has this ID and version.')
        path = get_settings().backend.uploads_dir.resolve() / 'modules' / (existing + '.zip')
        try:
            blob = await run_in_threadpool(review.read_bounded, path, selected.size_bytes)
        except (ValueError, OSError, RuntimeError):
            raise review.refused(409, 'Registered archive could not be verified.') from None
    else:
        blob = await review.fetch(source, offer_id, 'application/zip', selected.size_bytes)
    review.verify_bytes(blob, selected)
    return blob


@router.post('/proposal-sources/{source_id}/{offer_id}/register', response_model=review.PackageIdentity)
async def register_source_offer(source_id: review.SourceId, offer_id: review.OfferId, body: review.RegistrationRequest,
                                request: Request, response: Response, _admin: User = Depends(require_admin),
                                db: Session = Depends(get_db)):
    response.headers.update(review.NO_STORE)
    selected = body.selected
    with review.slot(review.outgoing):
        source = review.source_for(source_id)
        def authorize():
            claims = _recheck_review(source_id, source, request, db)
            review.check_receipt(body.review_receipt, source_id, source, offer_id, selected, claims)
        authorize()
        blob = await _read_offer(source, offer_id, selected, db)
        validated = await run_in_threadpool(_validate_inspection, blob, selected)
        if validated.compiled_ui is not None and validated.application_extension is None:
            raise review.refused(422, 'This package cannot be registered without publishing its interface.')
        db.rollback()
        await review.confirm(source, offer_id, selected)
        def store():
            with _package_store_slot():
                authorize()
                _store_package(blob, validated, db, build_ui=False)
        await run_in_threadpool(store)
    return selected


@router.post("/packages",response_model=PackageResponse)
def upload_package(package:UploadFile=File(...),_admin:User=Depends(require_admin),db:Session=Depends(get_db),expected_kind:Literal["theme"]|None=None):
    # A synchronous FastAPI handler runs in a worker: validation, compiler wait
    # and filesystem operations cannot monopolize the ASGI event loop.
    with _package_store_slot():
        blob = package.file.read(MAX_PACKAGE_BYTES + 1)
        try: validated=validate_module_package(blob)
        except ModulePackageError as exc: raise HTTPException(422,str(exc)) from exc
        if expected_kind == "theme" and validated.theme_extension is None:
            raise HTTPException(422, "Choose a theme-extension v1 package")
        return _store_package(blob, validated, db)


def _store_package(blob, validated, db, *, build_ui=True):
    """One immutable catalog path for uploads and inert built-in preparation."""
    by_version = (ModulePackage.module_id == validated.manifest.module_id,
                  ModulePackage.version == validated.manifest.version)
    # End this read before starting the compiler. An exact match still goes
    # through artifact verification; a known collision must not build anything.
    with Session(db.get_bind()) as lookup:
        registered = lookup.scalar(select(ModulePackage.sha256).where(*by_version))
    if registered is not None and registered != validated.sha256:
        raise _catalog_refusal(409, 'package.catalog_check', 'package_version_conflict')
    root=get_settings().backend.uploads_dir.resolve()/"modules"
    if root.is_symlink():
        raise HTTPException(409, 'Package archive directory could not be verified')
    path=root/f"{validated.sha256}.zip"
    if build_ui and validated.compiled_ui is not None:
        root.mkdir(parents=True, exist_ok=True)
        try:
            compile_ui_package(blob, validated)
        except CompiledUiBuildError as exc:
            if isinstance(exc, CompiledUiProcessError):
                from backend.system.diagnostics.catalog import compiler_case_reason, explain_case
                from backend.system.diagnostics.failures import note_failure
                stage, reason = 'package.ui_compile', compiler_case_reason(exc.reason)
                try:
                    note_failure(stage, reason)
                except Exception:
                    pass  # An optional observation cannot change the upload outcome.
                # Compiler output can contain arbitrary source text or host paths.
                # The admin response and support case share only the fixed explanation.
                status = 503 if reason in {'compiler_entry_unreadable', 'compiler_output_invalid'} else 422
                raise HTTPException(status, explain_case(stage, reason)['summary']) from None
            raise HTTPException(422, str(exc)) from exc
    record=ModulePackage(module_id=validated.manifest.module_id,version=validated.manifest.version,manifest=validated.manifest.model_dump(mode="json"),sha256=validated.sha256,size_bytes=validated.size_bytes,file_path=str(path),registrations=[x.model_dump(mode="json") for x in validated.manifest.registrations])
    existing = db.scalar(select(ModulePackage).where(*by_version))
    if existing is not None:
        if existing.sha256 != validated.sha256:
            raise _catalog_refusal(409, 'package.catalog_commit', 'package_version_conflict')
        _verify_catalog_zip(path, blob)
        record = existing
    else:
        # Stage all bytes before acquiring SQLite's writer lock. Publish by
        # no-replace hard link inside the short unique-row transaction.
        root.mkdir(parents=True, exist_ok=True)
        staged = root / ('.pending-' + secrets.token_hex(16))
        created = False
        try:
            with staged.open('xb') as archive: archive.write(blob)
            db.add(record)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                record = db.scalar(select(ModulePackage).where(*by_version))
                if record is None or record.sha256 != validated.sha256:
                    raise _catalog_refusal(409, 'package.catalog_commit', 'package_version_conflict') from None
                _verify_catalog_zip(path, blob)
            else:
                try:
                    os.link(staged, path)
                    created = True
                except FileExistsError:
                    _verify_catalog_zip(path, blob)
                db.commit()
        except Exception:
            if created: path.unlink(missing_ok=True)
            db.rollback()
            raise
        finally:
            staged.unlink(missing_ok=True)
    record.has_connector_settings = bool(validated.application_extension and validated.application_extension.connectors)
    record.has_kiosk_interface = bool(validated.application_extension and any(r.audience=='kiosk' for r in validated.application_extension.routes) and any('kiosk' in op.audiences for op in validated.application_extension.operations))
    return record


def _verify_catalog_zip(path, blob):
    try:
        if review.read_bounded(path, len(blob)) == blob:
            return
    except (OSError, ValueError, RuntimeError):
        pass
    raise HTTPException(409, 'Stored archive does not match the selected package')

@router.get("/packages",response_model=list[PackageResponse])
def list_packages(_admin:User=Depends(require_admin),db:Session=Depends(get_db)):
    from backend.applications.runtime.gateway import load_application_package, ApplicationGatewayError
    result = []
    for package in db.scalars(select(ModulePackage).order_by(ModulePackage.module_id,ModulePackage.version)):
        item = PackageResponse.model_validate(package)
        if (package.manifest.get('entrypoints') or {}).get('core') == 'application-extension.json':
            try:
                definition = load_application_package(package).application_extension
                item.has_connector_settings = bool(definition.connectors)
                item.has_kiosk_interface = any(r.audience=='kiosk' for r in definition.routes) and any('kiosk' in op.audiences for op in definition.operations)
            except (ApplicationGatewayError, ValueError, RuntimeError):
                pass  # Invalid/unavailable optional packages cannot hide Core administration.
        result.append(item)
    return result


@router.get("/compiled-ui/catalog")
def compiled_ui_catalog(
    authorization: str | None = Header(default=None),
    db:Session=Depends(get_db),
):
    packages = db.scalars(select(ModulePackage).order_by(ModulePackage.module_id, ModulePackage.version))
    items = []
    for package in packages:
        if (package.manifest.get("entrypoints") or {}).get("ui") != "compiled-ui.json":
            continue
        if not _application_package_is_active(package, db):
            continue
        item = _compiled_catalog_item(package, db, authorization)
        if item is not None:
            items.append(item)
    return {
        "items": items
    }


def _retired_package_paths(package: ModulePackage) -> tuple[Path, Path]:
    """Retire only catalog-owned paths; obsolete payloads need not execute/parse."""
    if any(type(value) is not str or re.fullmatch(pattern, value) is None
           for value, pattern in ((package.module_id, MODULE_ID_PATTERN),
                                  (package.version, SEMVER_PATTERN),
                                  (package.sha256, r"[0-9a-f]{64}"))):
        raise HTTPException(409, "Package catalog identity is invalid")
    try:
        uploads = get_settings().backend.uploads_dir.resolve()
        archive = uploads / "modules" / f"{package.sha256}.zip"
        artifacts = compiled_artifacts_dir().resolve()
        artifact = artifacts / package.module_id / package.version / package.sha256
        if Path(package.file_path) != archive:
            raise ValueError("Unmanaged package archive")
        # Configured roots may resolve through deployment links; descendants
        # must remain their exact managed identities, including missing files.
        for path in (archive.parent, archive, artifacts / package.module_id,
                     artifact.parent, artifact):
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("Linked package retirement path")
        for path in (archive.parent, artifacts / package.module_id, artifact.parent, artifact):
            if path.exists() and not path.is_dir():
                raise ValueError("Invalid package artifact directory")
        if archive.exists() and not archive.is_file():
            raise ValueError("Invalid package archive file")
        return archive, artifact
    except (OSError, ValueError, RuntimeError, TypeError):
        raise HTTPException(409, "Package cleanup paths are outside the managed catalog or invalid") from None


@router.delete("/compiled-ui/packages/{module_id}/{version}")
def delete_compiled_ui_package(
    module_id: str,
    version: str,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    package = db.scalar(select(ModulePackage).where(
        ModulePackage.module_id == module_id,
        ModulePackage.version == version,
    ))
    entrypoints = package.manifest.get("entrypoints") if package is not None and isinstance(package.manifest, dict) else None
    if not isinstance(entrypoints, dict) or not (
        entrypoints.get("ui") == "compiled-ui.json"
        or entrypoints.get("core") == "application-extension.json"
    ):
        raise HTTPException(404, "Application or compiled UI package was not found")
    referenced = db.scalar(select(ModulePackageRetainedReference.reference_id).where(
        ModulePackageRetainedReference.package_id == package.id).limit(1))
    if referenced is not None:
        raise HTTPException(409, "Package has retained resource references; preserve or recover dependent data before retirement")
    if db.scalar(select(ModuleInstallation.id).where(ModuleInstallation.module_package_id == package.id).limit(1)) is not None:
        raise HTTPException(409, "Uninstall this package from devices before deleting it")
    if db.scalar(
        select(ApplicationExtensionInstallation.id).where(or_(
            ApplicationExtensionInstallation.module_package_id == package.id,
            ApplicationExtensionInstallation.previous_package_id == package.id,
        )).limit(1)
    ) is not None:
        raise HTTPException(409, "Disable and remove this application extension before deleting it")

    package_path, artifact_dir = _retired_package_paths(package)
    db.delete(package)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Package is still referenced; refresh before deleting it") from None
    shutil.rmtree(artifact_dir, ignore_errors=True)
    package_path.unlink(missing_ok=True)
    return {"status": "deleted", "module_id": module_id, "version": version}


@router.get("/compiled-ui/packages/{module_id}/{version}/retained-references")
def retained_package_references(module_id: str, version: str,
        _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    package = db.scalar(select(ModulePackage).where(ModulePackage.module_id == module_id, ModulePackage.version == version))
    if package is None: raise HTTPException(404, "Package was not found")
    rows = list(db.scalars(select(ModulePackageRetainedReference).where(
        ModulePackageRetainedReference.package_id == package.id)
        .order_by(ModulePackageRetainedReference.reference_id).limit(257)))
    return {"references": [{"reference_id": row.reference_id, "source": row.source,
        "resource_ref": row.resource_ref} for row in rows[:256]], "truncated": len(rows) > 256}


@router.get("/compiled-ui/assets/{module_id}/{version}/{sha256}/{asset_path:path}")
def compiled_ui_asset(module_id:str,version:str,sha256:str,asset_path:str,db:Session=Depends(get_db)):
    package = db.scalar(
        select(ModulePackage).where(
            ModulePackage.module_id == module_id,
            ModulePackage.version == version,
            ModulePackage.sha256 == sha256,
        )
    )
    if package is None:
        raise HTTPException(404, "compiled UI artifact was not found")
    if not _application_package_is_active(package, db):
        raise HTTPException(404, "compiled UI artifact was not found")
    validated = _validated_compiled_package(package)
    try:
        artifact = load_compiled_ui_artifact(validated)
        if validated.application_extension is not None:
            installation = db.scalar(select(ApplicationExtensionInstallation).where(
                ApplicationExtensionInstallation.module_package_id == package.id))
            artifact = application_ui_artifact(db, installation, validated)
    except CompiledUiBuildError as exc:
        raise HTTPException(404, str(exc)) from exc
    if artifact.built_ui_sha256:
        prefix = f'build/{artifact.built_ui_sha256}/'
        if not asset_path.startswith(prefix):
            raise HTTPException(404, 'compiled UI build changed')
        asset_path = asset_path[len(prefix):]
    target = (artifact.path / asset_path).resolve()
    if artifact.path.resolve() not in target.parents or not target.is_file():
        raise HTTPException(404, "compiled UI asset was not found")
    media_type = {
        ".mjs": "text/javascript; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json",
    }.get(target.suffix.lower())
    if artifact.built_ui_sha256:
        from backend.artifacts.provenance import read_asset, UiBuildEvidenceError
        # Do not expose build/source metadata through an executable asset route.
        if not asset_path.startswith('assets/'):
            raise HTTPException(404, 'compiled UI asset was not found')
        try:
            content = read_asset(artifact, asset_path)
        except UiBuildEvidenceError:
            raise HTTPException(404, 'compiled UI asset changed') from None
        return Response(content, media_type=media_type, headers={
            'Cache-Control': 'public, max-age=31536000, immutable', 'X-Content-Type-Options': 'nosniff'})
    return FileResponse(
        target,
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )

@router.post("/packages/{sha256}/devices/{device_id}/install", response_model=InstallationResponse)
def install_module(sha256: str, device_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db),
                   idempotency_key: str | None = Header(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
                   payload: AgentModuleInstallRequest | None = None):
    return module_management.install_module(sha256, device_id, _admin, db, idempotency_key,
        hardware_profile_approval=payload.hardware_profile_approval if payload is not None else None)


@router.get('/devices/{device_id}/hardware-profiles')
def hardware_profiles(device_id: str, response: Response, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Read-only candidates; neither catalog presence nor a saved setting is consent."""
    response.headers['Cache-Control'] = 'no-store'
    device = db.scalar(select(Device).where(Device.device_id == device_id))
    if device is None:
        raise HTTPException(404, 'Device was not found')
    support = read_runtime_features(db, device)
    items = []
    packages = list(db.scalars(select(ModulePackage).order_by(ModulePackage.module_id, ModulePackage.version)))
    for package in packages:
        item = PackageResponse.model_validate(package)
        profile = item.hardware_profile
        if profile is None:
            continue
        installed = db.scalar(select(ModuleInstallation).where(
            ModuleInstallation.device_id == device.id, ModuleInstallation.module_id == package.module_id))
        installation, request_id = None, None
        if installed is not None:
            installation = InstallationResponse.model_validate(installed).model_dump()
            command = db.scalar(select(DeviceCommand).where(DeviceCommand.device_id == device.id,
                DeviceCommand.command_id == installed.command_id))
            if command is not None:
                candidate = command.idempotency_key.rsplit(':', 1)[-1]
                if re.fullmatch(r'[0-9a-f]{32}', candidate):
                    request_id = candidate
        items.append({'module_id': package.module_id, 'name': package.manifest.get('name') or package.module_id,
            'version': package.version, 'sha256': package.sha256, 'profile': profile.model_dump(),
            'installation': installation, 'request_id': request_id,
            'installed_exact': installed is not None and installed.module_package_id == package.id})
    return {'device_id': device_id,
        'approval_supported': support is not None and HARDWARE_PROFILE_FEATURE in support.declaration['features'],
        'items': items, 'templates': provider_templates(support.declaration['features'] if support else (), packages=packages)}


class HardwareProviderPreparation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    template_id: str = Field(min_length=1, max_length=80)
    configuration: dict = Field(max_length=16)


@router.post('/devices/{device_id}/hardware-profiles/prepare')
def prepare_hardware_provider(device_id: str, body: HardwareProviderPreparation, response: Response,
                              _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Prepare only catalog bytes. No install/approval, command, /dev or reboot."""
    response.headers['Cache-Control'] = 'no-store'
    device = db.scalar(select(Device).where(Device.device_id == device_id))
    if device is None:
        raise HTTPException(404, 'Device was not found')
    if device.approved_at is None or device.revoked_at is not None:
        raise HTTPException(409, 'Device is not currently approved')
    try:
        support = read_runtime_features(db, device)
        blob = prepare_provider(body.template_id, body.configuration,
            features=support.declaration['features'] if support else (),
            packages=list(db.scalars(select(ModulePackage).order_by(ModulePackage.module_id, ModulePackage.version))))
        validated = validate_module_package(blob)
    except ValueError as exc:
        raise HTTPException(422, 'Invalid provider configuration: ' + str(exc)[:1000]) from exc
    profile = hardware_profile(validated.manifest)
    if profile is None:
        raise HTTPException(422, 'Template does not declare a hardware profile')
    with _package_store_slot():
        package = _store_package(blob, validated, db)
    return {'device_id': device_id, 'package_sha256': package.sha256,
            'profile_sha256': profile.profile_sha256, 'activation': 'not_requested'}


@router.get("/agent-catalog")
def agent_catalog(_admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Uploaded Agent packages AND installation rows, including missing packages."""
    packages = list(db.scalars(select(ModulePackage).order_by(ModulePackage.module_id, ModulePackage.version)))
    installs = list(db.execute(select(ModuleInstallation, Device)
        .join(Device, Device.id == ModuleInstallation.device_id)
        .order_by(Device.device_id, ModuleInstallation.module_id)))
    referenced = {row.module_package_id for row, _ in installs}
    items = []
    for package in packages:
        if "agent" not in package.manifest.get("runtimes", []) and package.id not in referenced:
            continue
        items.append({"module_id": package.module_id, "name": package.manifest.get("name") or package.module_id,
            "version": package.version, "sha256": package.sha256,
            "kind": "hardware_provider" if PackageResponse.model_validate(package).hardware_profile else "agent_module",
            "installations": []})
    by_sha = {item["sha256"]: item for item in items}
    by_id = {p.id: by_sha[p.sha256] for p in packages if p.sha256 in by_sha}
    for installation, device in installs:
        item = by_id.get(installation.module_package_id)
        if item is None:
            item = {"module_id": installation.module_id, "name": installation.module_id,
                    "version": installation.installed_version or installation.desired_version,
                    "sha256": None, "kind": "agent_module", "installations": []}
            items.append(item)
            by_id[installation.module_package_id] = item
        support = read_runtime_features(db, device)
        latest = db.scalar(select(DeviceCommand).where(DeviceCommand.device_id == device.id,
            DeviceCommand.command_id == installation.command_id))
        item["installations"].append({"device_id": device.device_id,
            "display_name": device.display_name or device.device_id,
            **InstallationResponse.model_validate(installation).model_dump(),
            "status": latest.status if latest is not None and latest.status != "succeeded" else installation.status,
            "uninstall_supported": support is not None and "module.uninstall" in support.declaration["command_types"]})
    return {"items": items}


class ModuleUninstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    package_sha256: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    expected_command_id: str | None
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    confirmation: str


@router.post("/{module_id}/devices/{device_id}/uninstall")
def uninstall_agent_module(module_id: str, device_id: str, body: ModuleUninstallRequest,
                           admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if re.fullmatch(MODULE_ID_PATTERN, module_id) is None or body.confirmation != module_id:
        raise HTTPException(409, "Confirm the exact module identity")
    return module_management.uninstall_module(module_id, device_id, admin, db,
        package_sha256=body.package_sha256, expected_command_id=body.expected_command_id,
        request_id=body.request_id)


@router.get("/{module_id}/devices/{device_id}/uninstall-requests/{request_id}")
def uninstall_outcome(module_id: str, device_id: str, request_id: str,
                      admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if re.fullmatch(MODULE_ID_PATTERN, module_id) is None or re.fullmatch(r"[0-9a-f]{32}", request_id) is None:
        raise HTTPException(422, "Invalid removal identity")
    device = db.scalar(select(Device).where(Device.device_id == device_id))
    if device is None:
        raise HTTPException(404, "Device was not found")
    key = module_management._lifecycle_idempotency_key(db, device=device,
        command_type="module.uninstall", module_id=module_id, legacy_key="",
        client_key=request_id, admin_id=admin.id)
    command = db.scalar(select(DeviceCommand).where(DeviceCommand.device_id == device.id,
        DeviceCommand.idempotency_key == key, DeviceCommand.command_type == "module.uninstall"))
    if command is None:
        raise HTTPException(404, "Removal request is not recorded")
    return {"request_id": request_id, "command_id": command.command_id,
            "status": command.status, "error": command.error}


@router.delete("/agent-packages/{sha256}")
def delete_agent_package(sha256: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Retire bytes only after every device has confirmed complete removal."""
    package = db.scalar(select(ModulePackage).where(ModulePackage.sha256 == sha256))
    if package is None or "agent" not in package.manifest.get("runtimes", []):
        raise HTTPException(404, "Agent package was not found")
    archive, _ = _retired_package_paths(package)
    # Serialize catalog retirement with module install/result transactions.
    from backend.applications.authority.metadata import authority_transaction
    db.rollback()
    with authority_transaction(db):
        package = db.scalar(select(ModulePackage).where(ModulePackage.sha256 == sha256))
        if package is None:
            raise HTTPException(404, "Agent package was not found")
        if db.scalar(select(ApplicationExtensionInstallation.id).where(or_(
                ApplicationExtensionInstallation.module_package_id == package.id,
                ApplicationExtensionInstallation.previous_package_id == package.id)).limit(1)) is not None:
            raise HTTPException(409, "Package is still referenced by a Core application")
        for installation in db.scalars(select(ModuleInstallation).where(ModuleInstallation.module_id == package.module_id)):
            command = db.scalar(select(DeviceCommand).where(
                DeviceCommand.command_id == installation.command_id,
                DeviceCommand.device_id == installation.device_id))
            if (installation.status != "uninstalled" or installation.enabled
                    or installation.installed_version is not None or installation.data_retained
                    or command is None or command.command_type != "module.uninstall"
                    or command.status != "succeeded" or command.result.get("status") != "uninstalled"
                    or command.result.get("module_id") != installation.module_id):
                raise HTTPException(409, "Confirm full removal on every device before deleting this package")
            if installation.module_package_id == package.id:
                db.delete(installation)
        if db.scalar(select(ModulePackageRetainedReference.reference_id).where(
                ModulePackageRetainedReference.package_id == package.id).limit(1)) is not None:
            raise HTTPException(409, "Package has retained resource references")
        if db.scalar(select(DeviceCommand.id).where(
                DeviceCommand.command_type == "module.install",
                DeviceCommand.payload["module_id"].as_string() == package.module_id,
                DeviceCommand.status.in_(("queued", "delivered"))).limit(1)) is not None:
            raise HTTPException(409, "Package installation is pending")
        for old_command in db.scalars(select(DeviceCommand).where(
                DeviceCommand.command_type == "module.install",
                DeviceCommand.payload["sha256"].as_string() == sha256)):
            if old_command.status == "expired" and old_command.delivered_at is not None:
                raise HTTPException(409, "A prior package installation is unconfirmed")
            # Keep receipt identity/status, not an undeletable second ZIP copy.
            old_command.payload = {key: value for key, value in old_command.payload.items()
                                   if key != "package_base64"}
        # Files first: failure keeps a visible catalog record for recovery.
        db.flush()
        archive.unlink(missing_ok=True)
        db.delete(package)
    return {"status": "deleted", "sha256": sha256}


@router.post("/{module_id}/devices/{device_id}/disable", response_model=InstallationResponse)
def disable_module(module_id: str, device_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db),
                   idempotency_key: str | None = Header(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")):
    return module_management.disable_module(module_id, device_id, _admin, db, idempotency_key)


@router.get("/registrations",response_model=list[dict])
def registrations(_admin:User=Depends(require_admin),db:Session=Depends(get_db)):
    result=[]
    for package in db.scalars(select(ModulePackage)):
        if (package.manifest.get("entrypoints") or {}).get("ui") == "runtime-extension.json":
            continue
        if not _application_package_is_active(package, db):
            continue
        for item in package.registrations or []: result.append({"module_id":package.module_id,"version":package.version,**item})
    return result
