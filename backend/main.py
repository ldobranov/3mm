import asyncio
import json
import logging
import os
import stat
from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends, HTTPException
from fastapi.routing import iter_route_contexts
from backend.accounts.dependencies import guard_user_session
from backend.devices.body_limit import DeviceBodyLimitMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
import sqlite3
from starlette.middleware.base import BaseHTTPMiddleware

import backend.db.association_tables  # noqa: F401 - Import to ensure tables are created
import backend.db.audit_log  # noqa: F401
import backend.db.role  # noqa: F401 - Import to ensure tables are created
import backend.db.user  # noqa: F401
from backend.config import get_settings
from backend.storage.public_assets import get_asset_storage

# Import database and models first
from backend.database import get_db, init_db
from backend.applications.management.api import router as application_extensions_router
from backend.applications.management.access_api import router as application_authority_router
from backend.applications.events.api import router as application_events_router
from backend.applications.operations_api import router as application_operations_router
from backend.installation.api import router as installation_peers_router
from backend.system.backups.api import router as backups_router
from backend.system.diagnostics.api import router as diagnostics_router
from backend.system.audit.api import router as audit_router
from backend.accounts.sessions.refresh import router as refresh_router
from backend.devices.pairing.api import router as device_pairing_router
from backend.devices.platform.api import router as device_platform_router
from backend.devices.telemetry.ingest_api import router as device_ingest_router
from backend.devices.registry.api import router as device_registry_router
from backend.devices.commands.api import router as device_commands_router
from backend.devices.telemetry.state_api import router as device_state_router
from backend.devices.capabilities.api import router as device_capabilities_router
from backend.devices.features.api import router as device_runtime_features_router
from backend.devices.capabilities.state_api import router as device_capability_state_router
from backend.devices.telemetry.events_api import router as device_events_router
from backend.devices.updates.delivery_api import router as node_update_delivery_router
from backend.accounts.access.groups_api import router as group_router
from backend.localization.api import router as language_router
from backend.artifacts.api import router as modules_router
from backend.artifacts.offer_delivery import router as package_offer_router
from backend.accounts.access.permissions_api import router as permission_router
from backend.accounts.access.roles_api import router as role_router
from backend.accounts.sessions.api import router as session_router
from backend.system.updates.api import router as system_updates_router
from backend.system.control import router as system_control_router
from backend.devices.hardware_interfaces import router as hardware_interfaces_router
from backend.system.network_recovery.api import router as network_recovery_router
from backend.devices.updates.api import router as node_updates_router
from backend.system.updates.policy import system_update_check_manager
from backend.system.components import CoreComponents
from backend.system.diagnostics.failures import HttpFailureMiddleware, note_database_error

# Import all route routers
from backend.settings.api import router as settings_router
from backend.accounts.users_api import router as user_router



app_settings = get_settings()


# Configure logging. Service managers can redirect stdout/stderr to persistent
# storage without the application mutating a tracked file at import time.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger("backend_debug")


# Custom JSON response class that preserves Unicode characters
class UnicodeJSONResponse(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(
            content,
            ensure_ascii=False,
            allow_nan=False,
            indent=None,
            separators=(",", ":"),
        ).encode("utf-8")


def _language_packages():
    from backend.localization.packages import BundledLanguagePackages
    return BundledLanguagePackages(get_db, app_settings)


def _runtime_authority():
    import pwd,grp
    from backend.applications.runtime.platform import CoreRuntimeAuthorityServer
    runtime=pwd.getpwnam(app_settings.applications.runtime_user)
    if runtime.pw_uid==os.geteuid():
        raise ValueError("Core and Runtime require distinct OS principals")
    # Missing optional connector principal must not take down SDK admission.
    try:
        connector_uid = pwd.getpwnam(app_settings.applications.connector_worker_user).pw_uid
        if connector_uid in {0, os.geteuid(), runtime.pw_uid}: connector_uid = None
    except KeyError: connector_uid = None
    return CoreRuntimeAuthorityServer(app_settings.applications.authority_socket,
        app_settings.applications.key_root,runtime_uid=runtime.pw_uid,
        group=grp.getgrgid(runtime.pw_gid).gr_name,runtime_root=app_settings.applications.root,
        connector_worker_path=app_settings.applications.connector_worker_socket, connector_worker_uid=connector_uid)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Database readiness is required; optional functionality may be degraded."""
    init_db()
    # The pinned FastAPI builds included-router dependencies lazily. Prepare
    # their cached schemas before readiness, without executing any request.
    for _ in iter_route_contexts(app.routes):
        pass
    components = CoreComponents()
    app.state.core_components = components
    try:
        await components.start("language_extensions", _language_packages)
        await components.start("runtime_authority", _runtime_authority, check=lambda service: service.is_running)
        await components.start("system_updates", lambda: system_update_check_manager, task_attribute="_worker_task")
        yield
    finally:
        await components.close()


# Configure FastAPI to use Unicode-preserving JSON encoder
app = FastAPI(default_response_class=UnicodeJSONResponse, lifespan=lifespan,
              dependencies=[Depends(guard_user_session)])


class CustomErrorHandlerMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        try:
            response = await call_next(request)
            return response
        except RequestValidationError as exc:
            return UnicodeJSONResponse(
                status_code=422,
                content={"error": "Validation Error", "details": exc.errors()},
            )
        except Exception as exc:
            if isinstance(exc, (DBAPIError, sqlite3.Error)):
                # The inner observed stage stays first. On other routes retain
                # the driver code, never the SQL, parameters or exception text.
                note_database_error('core.database', exc.orig if isinstance(exc, DBAPIError) else exc)
            return UnicodeJSONResponse(
                status_code=500,
                content={"error": "Internal Server Error"},
            )


# Add middleware to FastAPI app
app.add_middleware(CustomErrorHandlerMiddleware)
app.add_middleware(DeviceBodyLimitMiddleware)
app.add_middleware(HttpFailureMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=app_settings.backend.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],  # Allow all HTTP methods
    allow_headers=["*"],  # Allow all headers
    # Browser file downloads verify these digests across the frontend/API ports.
    expose_headers=["Authorization-Token", "X-Content-SHA256", "X-Chunk-SHA256", "X-3mm-Trace-Id", "X-3mm-Package-Review"],
)

class PublicAssetFiles(StaticFiles):
    """A missing optional store must not keep the management API from booting."""

    async def check_config(self) -> None:
        # Called on the first asset request, not at import. Starlette retries
        # this check after a failure; a later upload can create the directory.
        try:
            info = await asyncio.to_thread(os.stat, self.directory)
        except FileNotFoundError:
            raise HTTPException(404) from None
        except OSError:
            raise HTTPException(503, "Public assets unavailable") from None
        if not stat.S_ISDIR(info.st_mode):
            raise HTTPException(503, "Public assets unavailable")


app.mount("/uploads", PublicAssetFiles(directory=get_asset_storage(app_settings).root, check_dir=False), name="uploads")


@app.get("/health", tags=["system"])
def health():
    return {"status": "ok"}


@app.get("/ready", tags=["system"])
def readiness():
    db = next(get_db())
    try:
        db.execute(text("SELECT 1"))
    finally:
        db.close()
    return {"status": "ready"}


app.include_router(settings_router)
app.include_router(user_router, prefix="/api/user")
app.include_router(device_pairing_router)
app.include_router(device_platform_router)
app.include_router(device_ingest_router)
app.include_router(device_registry_router)
app.include_router(device_commands_router)
app.include_router(node_update_delivery_router)
app.include_router(node_updates_router)
app.include_router(device_state_router)
app.include_router(device_capabilities_router)
app.include_router(device_runtime_features_router)
app.include_router(device_capability_state_router)
app.include_router(device_events_router)
app.include_router(modules_router)
app.include_router(package_offer_router)
app.include_router(application_extensions_router)
app.include_router(application_authority_router)
if os.getenv("THREE_MM_LOCAL_SESSIONS") == "1" or os.getenv("THREE_MM_SESSION_LINKS") == "1":
    # Never mount the old user-id-only prototype. Both M20 and human authority
    # are checked continuously by this exact UI-bound isolated-worker connector.
    from backend.database import engine
    from backend.applications.sessions.api import application_session_router
    from backend.applications.sessions.runtimes import configured_browser_service
    app.include_router(application_session_router(configured_browser_service(engine)))
app.include_router(application_events_router)
app.include_router(application_operations_router)
app.include_router(installation_peers_router)
app.include_router(system_updates_router)
app.include_router(system_control_router)
app.include_router(hardware_interfaces_router)
app.include_router(network_recovery_router)
app.include_router(backups_router)
app.include_router(diagnostics_router)
app.include_router(refresh_router, prefix="/api")
app.include_router(session_router, prefix="/api")
app.include_router(audit_router, prefix="/api")
app.include_router(permission_router, prefix="/api")
# Remove duplicated role and group routes - they are handled by /api/ prefixed routes
app.include_router(role_router, prefix="/api")
app.include_router(group_router, prefix="/api")
app.include_router(language_router, prefix="/api")

# Removed excessive debug logging for cleaner startup


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.main:app",
        host=app_settings.backend.host,
        port=app_settings.backend.port,
        reload=True,
    )
