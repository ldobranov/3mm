"""Declared current-administrator module/capability operations. No URL proxy."""
from contextlib import contextmanager
from typing import Literal
import hashlib
import json
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from backend.db.device import Device, DeviceCapabilityState, DeviceCommand
from backend.db.module import ModulePackage
from backend.db.module import ApplicationExtensionInstallation
from backend.db.user import User
from backend.accounts.dependencies import require_admin
from backend.devices.modules import lifecycle as modules
from backend.applications.authority.access import resolve_application_principal
from backend.applications.authority import management as authority
from backend.applications.authority.management import AuthorityManagementError, _UI_TRUST_SNAPSHOT
from backend.applications.authority.keys import AuthorityReviewKeyError
from backend.devices.commands.queue import queue_command, DeviceCommandError, require_control_authority
from backend.devices.commands.notifier import device_command_notifier
from backend.devices.capabilities.registry import capability_catalog
from backend.devices.operations import capability_snapshot
from backend.storage.sessions import get_db
from packages.protocol.node_security import bounded_node_message
from packages.protocol.application_resources import ResourceScope, ResourceDiscoveryRequestV1

router = APIRouter()
ROOT = '/{module_id}/ui-host/{entrypoint_id}'


@router.post('/admin/domain-setup/{step}')
async def setup_domain(step: Literal['status', 'preview', 'apply', 'confirm'], request: Request,
                       response: Response, admin: User = Depends(require_admin),
                       authorization: str = Header(default='')):
    """Core-only. No application operation, arbitrary proxy or stored API credential."""
    import asyncio
    import re
    import socket
    import struct
    import stat
    from components.system_runtime.managed_services import valid_domain, CATALOG
    response.headers['Cache-Control'] = 'no-store'
    if request.headers.get('content-type', '').split(';')[0] != 'application/json':
        raise HTTPException(415, 'Expected JSON')
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > 2048:
            raise HTTPException(413, 'Too large')
        raw.extend(part)
    try:
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError()
        if step == 'preview':
            if (set(body) != {'zone', 'hostname', 'token'} or not valid_domain(body['zone'])
                    or not valid_domain(body['hostname']) or not isinstance(body['token'], str)
                    or not re.fullmatch(r'[A-Za-z0-9._-]{20,250}', body['token'])):
                raise ValueError()
        elif step != 'status':
            if (set(body) != {'plan', 'approved'} or body['approved'] is not True
                    or not isinstance(body['plan'], str) or not re.fullmatch('[a-f0-9]{64}', body['plan'])):
                raise ValueError()
        elif body:
            raise ValueError()
    except (ValueError, RecursionError):
        raise HTTPException(422, 'Invalid setup request') from None

    def exchange():
        path = CATALOG / 'domain-setup.json'
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError()
        pin = json.loads(path.read_bytes())
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
            peer.settimeout(22)
            peer.connect('/run/3mm-domain-setup/control')
            _, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid == 0 or uid != pin['uid']:
                raise ValueError()
            binding = hashlib.sha256(f'{admin_id}:{authorization}'.encode()).hexdigest()
            peer.sendall(json.dumps(dict(body, step=step, binding=binding)).encode())
            reply = json.loads(peer.recv(8193))
            if not isinstance(reply, dict) or set(reply) - {'status', 'hostname', 'zone', 'plan', 'deadline',
                                                          'domains', 'provider', 'new_connector'}:
                raise ValueError()
            return reply

    admin_id = admin.id
    try:
        return await asyncio.to_thread(exchange)
    except (AttributeError, OSError, KeyError, TypeError, ValueError, RecursionError):
        raise HTTPException(409, 'Check domain setup status') from None


class ReadBinding(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    artifact_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    built_ui_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


@router.post(ROOT+'/host/inventory')
def inventory(module_id: str, entrypoint_id: str, body: ReadBinding, response: Response,
              authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    from backend.applications.management.host_inventory import observe
    response.headers['Cache-Control'] = 'no-store'
    binding = _binding(entrypoint_id, body.artifact_sha256, body.built_ui_sha256)
    with _read(db, module_id, binding, authorization, 'host.inventory') as current:
        instance = current.scalar(select(ApplicationExtensionInstallation.instance_id).where(
            ApplicationExtensionInstallation.module_id == module_id))
    # Do not keep a trust snapshot or database transaction open over host I/O.
    value = observe()
    if value is None:
        raise HTTPException(503, 'Host inventory unavailable')
    with _read(db, module_id, binding, authorization, 'host.inventory') as current:
        if not instance or instance != current.scalar(select(ApplicationExtensionInstallation.instance_id).where(
                ApplicationExtensionInstallation.module_id == module_id)):
            raise HTTPException(409, 'Application installation changed')
        return value


class HostChange(ReadBinding):
    service: str = Field(pattern=r'^[a-z][a-z0-9-]{0,47}$')
    operation: Literal['install', 'start', 'stop', 'restart', 'configure', 'security', 'tls_issue', 'tls_renew',
                       'token_activate', 'token_revoke', 'provider', 'tunnel_connect', 'tunnel_create',
                       'dns_change', 'route_change', 'route_create', 'route_publish', 'access_change']
    hostname: str | None = Field(default=None, min_length=3, max_length=253)
    template: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9-]{0,47}$')
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    profile: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9-]{0,47}$')
    plan_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = False


def _host_identity(db, module_id, entrypoint_id, authorization, body):
    from backend.accounts.tokens import decode_token
    from backend.applications.management.api import _administration_read
    binding = _binding(entrypoint_id, body.artifact_sha256, body.built_ui_sha256)
    with _administration_read(db, module_id, binding, authorization, 'host.' + body.operation, action=body.operation not in ('security', 'provider')) as current:
        user = resolve_application_principal(authorization, current)
        claims = decode_token(authorization.split(' ', 1)[1].strip())
        app = current.scalar(select(ApplicationExtensionInstallation).where(
            ApplicationExtensionInstallation.module_id == module_id))
        scope = [module_id, app.instance_id, app.authority_incarnation, app.authority_epoch,
                 entrypoint_id, body.artifact_sha256, body.built_ui_sha256,
                 user.subject_id, claims['sid'], claims['jti']]
        return dict(requested_by_user_id=user.user_id, session_id=claims['sid'],
                    binding=hashlib.sha256(json.dumps(scope).encode()).hexdigest())


class CredentialRequest(ReadBinding):
    service: str = Field(pattern=r'^[a-z][a-z0-9-]{0,47}$')
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')


class WrappedCredential(CredentialRequest):
    confirmed: bool
    challenge: str = Field(pattern=r'^[a-f0-9]{64}$')
    expires_at: int = Field(gt=0, lt=2**53)
    wrapped: str = Field(pattern=r'^[a-f0-9]{768}$')


def _credential(module_id, entrypoint_id, body, response, authorization, db):
    from backend.config import get_settings
    from components.system_runtime.update_helper_client import UpdateHelperClient, UpdateHelperError
    response.headers['Cache-Control'] = 'no-store'
    stage = isinstance(body, WrappedCredential)
    if stage and not body.confirmed:
        raise HTTPException(422, 'Confirmation required')

    def authorize():
        read = HostChange(**body.model_dump(include=set(CredentialRequest.model_fields)), operation='security')
        write = read.model_copy(update={'operation': 'token_activate'})
        identity = _host_identity(db, module_id, entrypoint_id, authorization, read)
        if _host_identity(db, module_id, entrypoint_id, authorization, write) != identity:
            raise HTTPException(409, 'Host operation binding changed')
        return identity

    identity = authorize()
    payload = dict(action='host_stage_credential' if stage else 'host_prepare_credential',
                   module_id=module_id, operation='token_activate', service=body.service,
                   request_id=body.request_id, **identity)
    if stage:
        payload.update(challenge=body.challenge, expires_at=body.expires_at, wrapped=body.wrapped)
    try:
        helper = UpdateHelperClient(get_settings().updates.helper_socket, timeout_seconds=30)
        value = helper.managed_service(payload)
    except (ValueError, UpdateHelperError):
        raise HTTPException(409, 'Check service status before retrying') from None
    if authorize() != identity:
        raise HTTPException(409, 'Host operation binding changed')
    return value


async def _credential_body(request: Request, step: Literal['prepare', 'stage']):
    # FastAPI's default validation response includes the offending input.
    # Do not echo it even if a caller mistakenly supplied a raw credential.
    raw = bytearray()
    if request.headers.get('content-type', '').partition(';')[0].strip().lower() != 'application/json':
        raise HTTPException(415, 'Expected JSON')
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 2048:
            raise HTTPException(413, 'Credential request too large')
        raw.extend(chunk)
    try:
        model = CredentialRequest if step == 'prepare' else WrappedCredential
        return model.model_validate_json(raw)
    except ValueError:
        raise HTTPException(422, 'Invalid credential request') from None


@router.post(ROOT+'/host/credential/{step}')
def service_credential(module_id: str, entrypoint_id: str, response: Response, body=Depends(_credential_body),
                       authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    return _credential(module_id, entrypoint_id, body, response, authorization, db)


class RouteQuery(ReadBinding):
    operation: Literal['provider'] = 'provider'
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    service: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9-]{0,47}$')


@router.post(ROOT+'/host/routes')
def host_routes(module_id: str, entrypoint_id: str, body: RouteQuery, response: Response,
                authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    return _host_exchange(db, module_id, entrypoint_id, authorization, body, 'routes')


@router.post(ROOT+'/host/route-templates')
def host_route_templates(module_id: str, entrypoint_id: str, body: RouteQuery, response: Response,
                         authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    if body.service is not None:
        raise HTTPException(422, 'Invalid template query')
    return _host_exchange(db, module_id, entrypoint_id, authorization, body, 'route_templates')


@router.post(ROOT+'/host/route-publishers')
def host_route_publishers(module_id: str, entrypoint_id: str, body: RouteQuery, response: Response,
                          authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    if body.service is not None:
        raise HTTPException(422, 'Invalid publisher query')
    return _host_exchange(db, module_id, entrypoint_id, authorization, body, 'route_publishers')


class PublisherSetup(CredentialRequest):
    service: Literal['device-routes']
    operation: Literal['route_publish'] = 'route_publish'
    hostname: str = Field(min_length=3, max_length=253)
    endpoints: list[dict] = Field(max_length=16)
    plan_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = False


@router.post(ROOT+'/host/publisher-setup/{step}')
def setup_publisher(module_id: str, entrypoint_id: str, step: Literal['preview', 'approve'],
                    body: PublisherSetup, response: Response, authorization: str | None = Header(default=None),
                    db: Session = Depends(get_db)):
    """First-party administration only. No command, paths, credentials or grants from a package."""
    response.headers['Cache-Control'] = 'no-store'
    if (step == 'approve') != body.confirmed or body.confirmed != bool(body.plan_id):
        raise HTTPException(422, 'Invalid publisher confirmation')
    return _host_exchange(db, module_id, entrypoint_id, authorization, body, 'publisher_' + step)


class DestinationRequest(CredentialRequest):
    operation: Literal['destination_add', 'destination_define', 'destination_policy', 'destination_retire'] = 'destination_add'
    enabled: bool | None = Field(default=None, strict=True)
    source: dict | None = None
    origin: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9-]{0,47}$')
    destination: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9-]{0,47}$')
    plan_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = Field(default=False, strict=True)


@router.post(ROOT+'/host/destinations/{step}')
def host_destinations(module_id: str, entrypoint_id: str, step: Literal['list', 'options', 'preview', 'approve'],
                      body: DestinationRequest, response: Response, authorization: str | None = Header(default=None),
                      db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    from components.system_runtime.managed_services import ROUTE_LABEL
    import re
    changing = step in ('preview', 'approve')
    defining = body.operation == 'destination_define'
    policy = body.operation == 'destination_policy'
    retiring = body.operation == 'destination_retire'
    if ((changing and not (policy or retiring)) != bool(body.origin) or (changing and not policy) != bool(body.destination)
            or (not changing and (defining or policy or retiring) != (step == 'options'))
            or (changing and (defining or policy)) != (body.source is not None)
            or (changing and policy) != (body.enabled is not None)
            or policy and body.source is not None and body.source.get('kind') not in ('local', 'lan')
            or body.destination and (body.destination == 'absent' or not re.fullmatch(ROUTE_LABEL, body.destination))
            or (step == 'approve') != body.confirmed or body.confirmed != bool(body.plan_id)):
        raise HTTPException(422, 'Invalid destination request')
    if body.source is not None:
        from components.system_runtime.destination_pool import source
        try:
            source(body.source)
        except ValueError:
            raise HTTPException(422, 'Invalid destination source') from None
    stage = 'destination_' + step if changing else 'destinations'
    return _host_exchange(db, module_id, entrypoint_id, authorization, body, stage)


def _application_sources(db):
    from backend.applications.public_web.routes import build_public_route_registry, ApplicationPublicWebError
    from components.system_runtime.destination_pool import source
    with Session(db.get_bind().engine) as current:
        try:
            routes = build_public_route_registry(current)
        except ApplicationPublicWebError:
            raise HTTPException(409, 'Public application registry unavailable') from None
        active = set(current.scalars(select(ApplicationExtensionInstallation.id).where(
            ApplicationExtensionInstallation.authority_mode != 'compatibility')))
        result = []
        for binding in routes:
            route = binding.route
            if binding.installation_id not in active or 'GET' not in route.methods:
                continue
            try:
                result.append(source(dict(kind='application', module=binding.module_id,
                                          package=binding.package_id, path=route.path)))
            except ValueError:
                continue  # No templates or user-provided paths.
        return result[:128]


@router.post(ROOT+'/host/services/{stage}')
def host_change(module_id: str, entrypoint_id: str, stage: Literal['preview', 'apply', 'receipt', 'security', 'provider', 'confirm'],
                body: HostChange, response: Response, authorization: str | None = Header(default=None),
                db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    from components.system_runtime.managed_services import EXTERNAL, CREATION, valid_domain
    mutation = stage in ('apply', 'confirm')
    if ((stage == 'security') != (body.operation == 'security')
            or (stage == 'provider') != (body.operation == 'provider')
            or (body.template is not None) != (body.operation in CREATION and stage != 'receipt')
            or (body.hostname is not None) != (body.operation == 'route_publish' and stage != 'receipt')
            or body.hostname is not None and not valid_domain(body.hostname)
            or mutation != body.confirmed or mutation != (body.plan_id is not None)
            or (body.profile is not None) != (stage != 'receipt' and body.operation in EXTERNAL + ('configure',))):
        raise HTTPException(422, 'Invalid host plan or confirmation')
    return _host_exchange(db, module_id, entrypoint_id, authorization, body, stage)


def _host_exchange(db, module_id, entrypoint_id, authorization, body, stage):
    from backend.config import get_settings
    from components.system_runtime.update_helper_client import UpdateHelperClient, UpdateHelperError
    identity = _host_identity(db, module_id, entrypoint_id, authorization, body)
    payload = dict(action='host_' + stage, module_id=module_id, service=body.service,
                   operation=body.operation, request_id=body.request_id, **identity)
    if stage in ('publisher_preview', 'publisher_approve'):
        operations = ['provider', 'route_change', 'destination_add', 'destination_define', 'destination_retire']
        if body.endpoints:
            operations.append('destination_policy')
        for operation in operations:
            other = body.model_copy(update={'operation': operation})
            if _host_identity(db, module_id, entrypoint_id, authorization, other) != identity:
                raise HTTPException(409, 'Host operation binding changed')
        payload.update(hostname=body.hostname, endpoints=body.endpoints)
    if stage in ('preview', 'apply', 'confirm'):
        payload['profile'] = body.profile
        if body.template is not None:
            payload['template'] = body.template
        if body.hostname is not None:
            payload['hostname'] = body.hostname
    if stage in ('destination_preview', 'destination_approve'):
        if body.operation == 'destination_policy':
            payload['enabled'] = body.enabled
        elif body.operation == 'destination_retire':
            payload['destination'] = body.destination
        else:
            payload.update(origin=body.origin, destination=body.destination)
        if body.source is not None:
            if body.source['kind'] == 'application' and body.source not in _application_sources(db):
                raise HTTPException(409, 'Public route not available')
            payload['source'] = body.source
    if stage in ('apply', 'confirm', 'destination_approve', 'publisher_approve'):
        payload['plan_id'] = body.plan_id
    try:
        helper = UpdateHelperClient(get_settings().updates.helper_socket, timeout_seconds=30)
        value = helper.managed_service(payload)
    except (ValueError, UpdateHelperError):
        raise HTTPException(409, 'Host operation unavailable; check the original request before retrying') from None
    if stage == 'destinations' and body.operation == 'destination_define':
        value['applications'] = _application_sources(db) if value['applications'] else []
    if _host_identity(db, module_id, entrypoint_id, authorization, body) != identity:
        raise HTTPException(409, 'Host operation binding changed')
    return value


class ResourceInspectionRequest(ReadBinding):
    scopes: list[ResourceScope] = Field(min_length=1, max_length=16)

    @model_validator(mode='after')
    def bounded_selection(self):
        ResourceDiscoveryRequestV1(scopes=self.scopes)
        return self


@router.post(ROOT+'/resources/inspect')
def resources(module_id: str, entrypoint_id: str, body: ResourceInspectionRequest, response: Response,
        authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    from backend.applications.resources.discovery import discover_resources
    from packages.protocol.application_resources import ResourceDiscoveryRequestV1
    query = ResourceDiscoveryRequestV1(scopes=body.scopes)
    response.headers['Cache-Control'] = 'no-store'
    binding = _binding(entrypoint_id, body.artifact_sha256, body.built_ui_sha256)
    engine = db.get_bind().engine
    with _read(db, module_id, binding, authorization, 'resources.inspect') as current:
        app = current.scalar(select(ApplicationExtensionInstallation).where(ApplicationExtensionInstallation.module_id==module_id))
        identifier, instance = app.id, app.instance_id
    try:
        value = discover_resources(engine, identifier, instance, query.scopes)
    except (ValueError, RuntimeError, OSError, AuthorityManagementError, AuthorityReviewKeyError):
        raise HTTPException(409, 'Current resource observation is unavailable') from None
    with _read(db, module_id, binding, authorization, 'resources.inspect'):
        return value
DEVICE = r'^dev_[0-9a-f]{32}$'

class ActionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    _bounded = model_validator(mode='after')(bounded_node_message)
    artifact_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    built_ui_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    request_id: str = Field(pattern=r'^[0-9a-f]{32}$')
    device_id: str = Field(pattern=DEVICE)

class ModuleInstall(ActionRequest):
    package_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')

class ModuleDisable(ActionRequest):
    module_id: str = Field(pattern=r'^[a-z0-9]+(?:[.-][a-z0-9]+)+$')

class CapabilityInvoke(ActionRequest):
    capability_id: str = Field(min_length=1,max_length=160)
    provider_type: str = Field(min_length=1,max_length=64)
    provider_id: str = Field(min_length=1,max_length=160)
    declaration_digest: str = Field(pattern=r'^[0-9a-f]{64}$')
    contract_version: str = Field(pattern=r'^\d+\.\d+$',max_length=20)
    action: str = Field(min_length=1,max_length=100)
    arguments: dict = Field(default_factory=dict)
    ttl_seconds: int = Field(default=15,ge=5,le=30)

class Replayed(Exception):
    def __init__(self, receipt): self.receipt = receipt


def _binding(entrypoint_id, source, build):
    from backend.applications.management.api import _administration_binding
    return _administration_binding(entrypoint_id, source, build)


def _device(db, device_id):
    item=db.scalar(select(Device).where(Device.device_id==device_id))
    if item is None: raise HTTPException(404,'Device was not found')
    return item


def _read(db,module_id,binding,authorization,operation):
    from backend.applications.management.api import _administration_read
    return _administration_read(db,module_id,binding,authorization,operation)


@router.get(ROOT+'/module-packages')
def packages(module_id:str,entrypoint_id:str,artifact_sha256:str,built_ui_sha256:str,response:Response,
             authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    response.headers['Cache-Control']='no-store'
    binding=_binding(entrypoint_id,artifact_sha256,built_ui_sha256)
    with _read(db,module_id,binding,authorization,'modules.list') as current:
        rows=current.scalars(select(ModulePackage).order_by(ModulePackage.module_id,ModulePackage.version))
        return [{'module_id':p.module_id,'version':p.version,'sha256':p.sha256,
                 'name':p.manifest.get('name') or p.module_id}
                for p in rows if 'agent' in p.manifest.get('runtimes',[])][:100]


@router.get(ROOT+'/devices/{device_id}/capabilities')
def capabilities(module_id:str,entrypoint_id:str,device_id:str,artifact_sha256:str,built_ui_sha256:str,response:Response,
                 authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    response.headers['Cache-Control']='no-store'
    with _read(db,module_id,_binding(entrypoint_id,artifact_sha256,built_ui_sha256),authorization,'capabilities.list') as current:
        return capability_catalog(current,_device(current,device_id))


@router.get(ROOT+'/devices/{device_id}/capability-state/{capability_id}')
def state(module_id:str,entrypoint_id:str,device_id:str,capability_id:str,artifact_sha256:str,built_ui_sha256:str,response:Response,
          authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    response.headers['Cache-Control']='no-store'
    with _read(db,module_id,_binding(entrypoint_id,artifact_sha256,built_ui_sha256),authorization,'capabilities.state') as current:
        device=_device(current,device_id)
        if not any(c.capability_id==capability_id and c.registered for c in capability_catalog(current,device)):
            raise HTTPException(409,'Capability is not currently registered')
        row=current.scalar(select(DeviceCapabilityState).where(DeviceCapabilityState.device_id==device.id,
            DeviceCapabilityState.capability_id==capability_id))
        if row is None: raise HTTPException(404,'Capability has no reported state')
        return capability_snapshot(device,row)


@router.get(ROOT+'/commands/{request_id}')
def command(module_id:str,entrypoint_id:str,request_id:str,artifact_sha256:str,built_ui_sha256:str,response:Response,
            authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    from backend.devices.commands.api import CommandStatusResponse
    response.headers['Cache-Control']='no-store'
    binding=_binding(entrypoint_id,artifact_sha256,built_ui_sha256)
    with _read(db,module_id,binding,authorization,'commands.get') as current:
        principal=resolve_application_principal(authorization,current)
        if len(request_id)!=32 or any(c not in '0123456789abcdef' for c in request_id):
            raise HTTPException(422,'Request identity is invalid')
        try: value=current.info[_UI_TRUST_SNAPSHOT].action_for(current,request_id)
        except AuthorityManagementError: raise HTTPException(404,'Request is not recorded') from None
        data=value['data'];request=data.get('result',{})
        if (data.get('operation')!='ui_administration' or data['actor'][0]!=principal.user_id
                or request.get('entrypoint_id')!=entrypoint_id or request.get('artifact_sha256')!=artifact_sha256 or request.get('built_ui_sha256')!=built_ui_sha256):
            raise HTTPException(403,'Request belongs to another actor or interface')
        row=current.scalar(select(DeviceCommand).where(DeviceCommand.command_id==request['command_id'],
            DeviceCommand.device_id==_device(current,request['device_id']).id))
        if row is None:raise HTTPException(409,'Command receipt is unavailable')
        return {'request_id':request_id,'device_id':request['device_id'],**CommandStatusResponse.model_validate(row,from_attributes=True).model_dump()}


@contextmanager
def _write(db,module_id,entrypoint_id,body,authorization,operation,receipt):
    from backend.applications.management.api import _installation, _active_package
    principal=resolve_application_principal(authorization,db)
    if principal.kind!='user' or not principal.is_admin: raise HTTPException(403,'Current administrator access is required')
    installation=_installation(db,module_id);installation_id=installation.id
    if installation.authority_mode=='compatibility':raise HTTPException(403,'Current native UI approval is required')
    manager=authority.configured_manager(db.get_bind().engine)
    request={'entrypoint_id':entrypoint_id,'operation':operation,**body.model_dump()}
    db.rollback()
    token=authorization.split(' ',1)[1].strip()
    try:
        with manager.ui_trust_write(installation_id,body.built_ui_sha256,token,body.request_id,request) as (current,mutation,actor,validated,saved):
            installation=_installation(current,module_id);package=_active_package(current,installation)
            route=next((r for r in validated.application_extension.routes if r.entrypoint_id==entrypoint_id),None)
            if (route is None or route.audience!='administrator' or operation not in route.administration_actions
                    or package.sha256!=body.artifact_sha256 or validated.sha256!=package.sha256):
                raise HTTPException(403,'Administrator action is not declared by this current route')
            if saved:raise Replayed({k:v for k,v in saved.items() if k not in {'replayed','historical'}})
            device=current.scalar(select(Device).where(Device.device_id==body.device_id).with_for_update())
            if device is None:raise HTTPException(404,'Device was not found')
            try:
                require_control_authority(current,device)
            except DeviceCommandError as exc:
                raise HTTPException(409, str(exc)) from exc
            receipt['saved']=saved
            yield current,mutation,device
    except (AuthorityManagementError,AuthorityReviewKeyError):
        raise HTTPException(403,'Current administrator UI approval/session is unavailable') from None


def _receipt(command,body,entrypoint_id,receipt):
    receipt['saved'].update(request_id=body.request_id,command_id=command.command_id,status=command.status,
        device_id=body.device_id,entrypoint_id=entrypoint_id,artifact_sha256=body.artifact_sha256,built_ui_sha256=body.built_ui_sha256)


def _module_action(module_id,entrypoint_id,body,authorization,db,operation):
    receipt={}
    principal=resolve_application_principal(authorization,db)
    if principal.kind!='user' or not principal.is_admin:raise HTTPException(403,'Current administrator access is required')
    admin=db.get(User,principal.user_id)
    @contextmanager
    def scope(preflight,device):
        with _write(preflight,module_id,entrypoint_id,body,authorization,operation,receipt) as values:yield values
    def queued(command):_receipt(command,body,entrypoint_id,receipt)
    client_key='ui:'+hashlib.sha256(json.dumps([module_id,entrypoint_id,body.artifact_sha256,body.built_ui_sha256,body.request_id]).encode()).hexdigest()
    try:
        if operation=='modules.install':
            modules.install_module(body.package_sha256,body.device_id,admin,db,client_key,write_scope=scope,on_queued=queued)
        else:
            modules.disable_module(body.module_id,body.device_id,admin,db,client_key,write_scope=scope,on_queued=queued)
        return receipt['saved']
    except Replayed as exc:return exc.receipt
    finally:db.rollback()


@router.post(ROOT+'/modules/install')
def install(module_id:str,entrypoint_id:str,body:ModuleInstall,response:Response,
            authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    response.headers['Cache-Control']='no-store'
    return _module_action(module_id,entrypoint_id,body,authorization,db,'modules.install')


@router.post(ROOT+'/modules/disable')
def disable(module_id:str,entrypoint_id:str,body:ModuleDisable,response:Response,
            authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    response.headers['Cache-Control']='no-store'
    return _module_action(module_id,entrypoint_id,body,authorization,db,'modules.disable')


@router.post(ROOT+'/capabilities/invoke')
def invoke(module_id:str,entrypoint_id:str,body:CapabilityInvoke,response:Response,
           authorization:str|None=Header(default=None),db:Session=Depends(get_db)):
    response.headers['Cache-Control']='no-store';receipt={}
    try:
        with _write(db,module_id,entrypoint_id,body,authorization,'capabilities.invoke',receipt) as (current,mutation,device):
            offer=next((c for c in capability_catalog(current,device) if c.capability_id==body.capability_id
                and c.provider_type==body.provider_type and c.provider_id==body.provider_id),None)
            if (offer is None or not offer.registered or offer.available is not True
                    or offer.contract_version!=body.contract_version or offer.declaration_digest!=body.declaration_digest):
                raise HTTPException(409,'Capability/provider contract changed or is unavailable')
            payload={'capability_id':body.capability_id,'action':body.action,'arguments':body.arguments,'contract_version':body.contract_version}
            from backend.applications.authority.metadata import read_device_control
            payload['provider_binding']={'provider_type':offer.provider_type,'provider_id':offer.provider_id,
                'provider_version':offer.provider_version,'declaration_digest':offer.declaration_digest,
                'control_generation':read_device_control(current,device.id).generation}
            key='ui.capability:'+hashlib.sha256(json.dumps([module_id,body.artifact_sha256,entrypoint_id,body.request_id]).encode()).hexdigest()
            command=queue_command(current,device=device,command_type='capability.invoke',payload=payload,
                idempotency_key=key,ttl_seconds=body.ttl_seconds)
            _receipt(command,body,entrypoint_id,receipt)
            device_pk=device.id
        device_command_notifier.notify(device_pk)
        return receipt['saved']
    except Replayed as exc:return exc.receipt
    except DeviceCommandError as exc:raise HTTPException(409,str(exc)) from exc
    finally:db.rollback()
