"""Real SDK/Core transport and approved admin UI; resource views never grant work."""
import os
from datetime import UTC, datetime, timedelta
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from backend.db.device import DeviceHeartbeat
from backend.db.module import ApplicationExtensionInstallation as Installation
from backend.db.session import UserSession
from backend.applications.management.api import router
from backend.applications.resources import discovery
from backend.applications.authority.management import AuthorityManagementError
from backend.tests.test_application_command_discovery import vertical, add_provider
from backend.tests.test_application_authority_management import installed, source_subject, source_installed, identity
from backend.tests.test_application_consent import allow, preview
from backend.tests.test_application_ui_authority import ui_app, adopt, managed_installed
from backend.storage.sessions import get_db
from packages.application_sdk import ApplicationPlatformError

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Actual sealed authority and Unix transport')


def test_signed_resource_view_distinguishes_access_readiness_and_missing_executor(vertical, monkeypatch):
    import pwd
    import backend.config as config
    s = vertical
    # Never probe the developer host's /run socket or depend on whether its
    # 3mm-connectors account exists. This case owns a known-absent worker path.
    settings = config.get_settings()
    missing_worker = s.runtime_socket.with_name('absent-connector.sock')
    assert not missing_worker.exists()
    applications = settings.applications.model_copy(update={
        'connector_worker_socket': missing_worker,
        'connector_worker_user': pwd.getpwuid(os.geteuid()).pw_name,
    })
    monkeypatch.setattr(config, 'get_settings', lambda: settings.model_copy(update={'applications': applications}))
    scopes = ['command:pulse', 'connector:business_api', 'command:not_declared']
    denied = s.sdk.discover_resources(scopes)
    assert denied['resources'][0]['access'] == 'required' and denied['resources'][0]['provider'] is None
    allow(s, preview(s), scopes=['command:pulse','connector:business_api'])
    add_provider(s)
    writes = []
    def trace(_connection, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith(('INSERT','UPDATE','DELETE','CREATE')): writes.append(statement)
    event.listen(s.engine, 'before_cursor_execute', trace)
    try: result = s.sdk.discover_resources(scopes)
    finally: event.remove(s.engine, 'before_cursor_execute', trace)
    command, connector, absent = result['resources']
    assert not writes and result['admission_required'] is True
    assert command['access'] == 'granted' and command['readiness'] == 'ready'
    assert command['selected_resource_id'] == s.configuration['TARGET_DEVICE_ID']
    assert connector['configured'] is True and connector['access'] == 'granted'
    assert connector['readiness'] == 'unavailable' and connector['reasons'] == ['provider_unavailable']
    assert absent['declared'] is False and absent['provider'] is None
    with s.engine.begin() as db:
        db.execute(update(DeviceHeartbeat).where(DeviceHeartbeat.device_id==1).values(received_at=datetime.now(UTC)-timedelta(days=1)))
    offline = s.sdk.discover_resources(['command:pulse'])['resources'][0]
    assert offline['access'] == 'granted' and offline['readiness'] == 'unavailable'
    assert offline['selected_resource_id'] == command['selected_resource_id']
    assert 'device_offline' in offline['reasons']


def test_subset_and_revoked_grants_never_reveal_an_unapproved_resource(vertical):
    s = vertical
    allow(s, preview(s), scopes=['connector:business_api'])
    row = s.sdk.discover_resources(['command:pulse'])['resources'][0]
    assert row['access'] == 'required' and row['configured'] is None and row['provider'] is None
    status = s.manager.inspect(1)
    s.manager.revoke(1, actor_token=s.token, request_id=identity(), expected_revision=status['grant_record_revision'])
    assert s.sdk.discover_resources(['connector:business_api'])['resources'][0]['provider'] is None
    with s.engine.begin() as db: db.execute(update(Installation).values(enabled=False, status='disabled'))
    with pytest.raises(ApplicationPlatformError): s.sdk.discover_resources(['command:pulse'])


@pytest.fixture
def resource_ui(ui_app):
    s = ui_app; adopt(s)
    app = FastAPI(); app.include_router(router)
    def database():
        with Session(s.engine) as db: yield db
    app.dependency_overrides[get_db] = database
    s.resource_body = {'artifact_sha256':s.validated.sha256, 'built_ui_sha256':s.build.built_ui_sha256, 'scopes':['command:pulse']}
    s.resource_url = f'/api/v1/application-extensions/{s.validated.manifest.module_id}/ui-host/operations/resources/inspect'
    with TestClient(app) as client:
        s.client = client
        yield s


@pytest.mark.parametrize('ui_app', ['administration_resources'], indirect=True)
def test_browser_reads_same_own_resource_without_a_service_token(resource_ui):
    s = resource_ui
    result = s.client.post(s.resource_url, headers={'Authorization':'Bearer '+s.token}, json=s.resource_body)
    assert result.status_code == 200, result.text
    assert result.headers['cache-control'] == 'no-store'
    assert result.json()['artifact_sha256'] == s.validated.sha256
    assert result.json()['resources'][0]['scope'] == 'command:pulse'
    assert result.json()['resources'][0]['access'] == 'granted'
    assert not any(name in result.text for name in ('socket_path','configuration','secret_ref','PRIVATE_MUST_NOT_APPEAR'))


@pytest.mark.parametrize('ui_app', ['administration_resources'], indirect=True)
@pytest.mark.parametrize('fault', ['anonymous','nonadmin','session','artifact','build','duplicate','path'])
def test_browser_denials_precede_resource_probes(resource_ui, monkeypatch, fault):
    s = resource_ui; body = dict(s.resource_body); token = s.token
    if fault == 'nonadmin': token = s.user_token
    if fault == 'session':
        with s.engine.begin() as db: db.execute(update(UserSession).where(UserSession.user_id==1).values(is_active=False))
    if fault == 'artifact': body['artifact_sha256'] = 'f'*64
    if fault == 'build': body['built_ui_sha256'] = 'f'*64
    if fault == 'duplicate': body['scopes'] = ['command:pulse']*2
    if fault == 'path': body['scopes'] = ['../../other']
    def forbidden(*args, **kwargs): pytest.fail('Denied read reached provider observation')
    monkeypatch.setattr(discovery, 'discover_resources', forbidden)
    headers = {} if fault == 'anonymous' else {'Authorization':'Bearer '+token}
    assert s.client.post(s.resource_url, headers=headers, json=body).status_code in {401,403,404,409,422}


@pytest.mark.parametrize('ui_app', ['administration_resources'], indirect=True)
def test_human_revocation_after_observation_discards_the_response(resource_ui, monkeypatch):
    s = resource_ui; original = discovery.discover_resources
    def revoke(*args, **kwargs):
        value = original(*args, **kwargs)
        with s.engine.begin() as db: db.execute(update(UserSession).where(UserSession.user_id==1).values(is_active=False))
        return value
    monkeypatch.setattr(discovery, 'discover_resources', revoke)
    result = s.client.post(s.resource_url, headers={'Authorization':'Bearer '+s.token}, json=s.resource_body)
    assert result.status_code in {401,403}


@pytest.mark.parametrize('ui_app', ['administration_resources'], indirect=True)
def test_service_authority_change_during_browser_probe_returns_no_partial_metadata(resource_ui, monkeypatch):
    def changed(*args, **kwargs): raise AuthorityManagementError('grant_not_current')
    monkeypatch.setattr(discovery, 'discover_resources', changed)
    s = resource_ui
    result = s.client.post(s.resource_url, headers={'Authorization':'Bearer '+s.token}, json=s.resource_body)
    assert result.status_code == 409
    assert 'provider' not in result.text and 'grant_not_current' not in result.text


@pytest.mark.parametrize('ui_app', ['administration'], indirect=True)
def test_existing_admin_read_declarations_do_not_imply_resource_inspection(resource_ui):
    s = resource_ui
    assert s.client.post(s.resource_url, headers={'Authorization':'Bearer '+s.token}, json=s.resource_body).status_code == 403


@pytest.mark.parametrize('ui_app', ['managed_provider'], indirect=True)
def test_provider_read_does_not_authorize_creation(resource_ui, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    monkeypatch.setattr(UpdateHelperClient, 'managed_service', lambda *_: pytest.fail('unexpected helper call'))
    s = resource_ui
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body.update(operation='route_create', service='demo', profile='green', template='pool', request_id='a'*32)
    assert s.client.post(s.resource_url.replace('resources/inspect', 'host/services/preview'),
                         headers={'Authorization': 'Bearer ' + s.token}, json=body).status_code == 403


@pytest.mark.parametrize('ui_app,allowed', [('destination_admin', True), ('route_publisher', False)], indirect=['ui_app'])
def test_destination_enrollment_requires_new_action(resource_ui, monkeypatch, allowed):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    from components.system_runtime.managed_services import validate_request
    s = resource_ui
    base = s.resource_url.replace('resources/inspect', 'host/destinations/')
    headers = {'Authorization': 'Bearer ' + s.token}
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body.update(request_id='a'*32, service='pool')
    calls = []

    def exchange(self, payload):
        validate_request(payload)
        calls.append(payload['action'])
        return {'request_id': payload['request_id']}

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', exchange)
    for step in ('list', 'preview', 'approve'):
        if step == 'preview':
            body.update(origin='app', destination='shop')
            for extra in ({'url': 'http://example.org'}, {'destination': 'absent'}, {'confirmed': True}):
                assert s.client.post(base+step, headers=headers, json=dict(body, **extra)).status_code == 422
            assert s.client.post(base+'approve', headers=headers, json=body).status_code == 422
        if step == 'approve':
            body.update(confirmed=True, plan_id='a'*64)
        assert s.client.post(base+step, headers=headers, json=body).status_code == (200 if allowed else 403)
    assert calls == (['host_destinations', 'host_destination_preview', 'host_destination_approve'] if allowed else [])


@pytest.mark.parametrize('ui_app,operation,allowed', [
    ('destination_policy', 'destination_policy', True), ('destination_define', 'destination_policy', False),
    ('destination_retire', 'destination_retire', True), ('destination_policy', 'destination_retire', False),
], indirect=['ui_app'])
def test_policy_is_independent_of_registration(resource_ui, operation, allowed, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    from components.system_runtime.managed_services import validate_request
    s = resource_ui
    base = s.resource_url.replace('resources/inspect', 'host/destinations/')
    headers = {'Authorization': 'Bearer ' + s.token}
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body.update(request_id='a'*32, service='pool', operation=operation)
    calls = []

    def exchange(self, payload):
        validate_request(payload)
        calls.append(payload['action'])
        return dict(request_id=payload['request_id'], entries=[])

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', exchange)
    for step in ('options', 'preview', 'approve'):
        if step == 'preview':
            if operation == 'destination_retire':
                body.update(destination='display')
            else:
                body.update(source=dict(kind='local', port=9100), enabled=False)
            for bad in [dict(origin='auto-1'), dict(enabled=1), dict(source=dict(kind='local', port=8080)),
                        dict(source=dict(kind='application', module='org.test', package=2, path='/'))]:
                assert s.client.post(base+step, headers=headers, json=dict(body, **bad)).status_code == 422
        if step == 'approve':
            body.update(confirmed=True, plan_id='a'*64)
        assert s.client.post(base+step, headers=headers, json=body).status_code == (200 if allowed else 403)
    assert calls == (['host_destinations', 'host_destination_preview', 'host_destination_approve'] if allowed else [])


@pytest.mark.parametrize('ui_app,allowed', [('destination_define', True), ('destination_admin', False)], indirect=['ui_app'])
def test_automatic_destination_admin(resource_ui, allowed, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    from components.system_runtime.managed_services import validate_request
    s = resource_ui
    base = s.resource_url.replace('resources/inspect', 'host/destinations/')
    headers = {'Authorization': 'Bearer ' + s.token}
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body.update(request_id='a'*32, service='pool', operation='destination_define')
    calls = []

    def exchange(self, payload):
        validate_request(payload)
        calls.append(payload['action'])
        return dict(request_id=payload['request_id'], applications=False, local_ports=[9100], lan_ports=[])

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', exchange)
    for step in ('options', 'preview', 'approve'):
        if step == 'preview':
            body.update(origin='auto-1', destination='display', source=dict(kind='local', port=9100))
            for source in [dict(kind='local', port=8080), dict(kind='application', module='org.fake', package=1, path='/admin'),
                           dict(kind='lan', ip='8.8.8.8', port=80), dict(kind='local', port=9100, url='invalid')]:
                assert s.client.post(base+step, headers=headers, json=dict(body, source=source)).status_code in (403, 409, 422)
        if step == 'approve':
            body.update(confirmed=True, plan_id='a'*64)
        assert s.client.post(base+step, headers=headers, json=body).status_code == (200 if allowed else 403)
    assert calls == (['host_destinations', 'host_destination_preview', 'host_destination_approve'] if allowed else [])


@pytest.mark.parametrize('ui_app,allowed', [('route_publisher', True), ('route_creator', False)], indirect=['ui_app'])
def test_publish_is_separate_and_only_accepts_typed_hostnames(resource_ui, monkeypatch, allowed):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    from components.system_runtime.managed_services import validate_request
    s = resource_ui
    base = s.resource_url.replace('resources/inspect', 'host/')
    headers = {'Authorization': 'Bearer ' + s.token}
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body['request_id'] = 'a'*32
    calls = []

    def exchange(self, payload):
        validate_request(payload)
        calls.append(payload)
        return {'request_id': payload['request_id']}

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', exchange)
    assert s.client.post(base+'route-publishers', headers=headers, json=body).status_code == 200
    body.update(operation='route_publish', service='demo', profile='green', template='pool', hostname='example.org')
    url = base+'services/'
    for extra in ({'hostname': None}, {'hostname': 'http://example.org'}, {'hostname': '127.0.0.1'},
                  {'operation': 'route_create'}, {'hostname': '*.example.org'}, {'upstream': 'internal'}):
        assert s.client.post(url+'preview', headers=headers, json=dict(body, **extra)).status_code == 422
    result = s.client.post(url+'preview', headers=headers, json=body)
    if not allowed:
        assert result.status_code == 403 and len(calls) == 1
        return
    assert result.status_code == 200
    body.update(plan_id='b'*64, confirmed=True)
    for stage in ('apply', 'confirm'):
        assert s.client.post(url+stage, headers=headers, json=body).status_code == 200
    assert [v['hostname'] for v in calls[1:]] == ['example.org']*3


@pytest.mark.parametrize('ui_app', ['route_creator'], indirect=True)
def test_route_creation_requires_explicit_approval_and_fixed_fields(resource_ui, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    from components.system_runtime.managed_services import validate_request
    s = resource_ui
    base = s.resource_url.replace('resources/inspect', 'host/')
    headers = {'Authorization': 'Bearer ' + s.token}
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body['request_id'] = 'a'*32
    calls = []

    def exchange(self, payload):
        validate_request(payload)
        calls.append(payload['action'])
        return {'request_id': payload['request_id']}

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', exchange)
    assert s.client.post(base+'route-templates', headers=headers, json=body).status_code == 200
    assert s.client.post(base+'route-templates', headers=headers, json=dict(body, service='demo')).status_code == 422
    body.update(operation='route_create', service='demo', profile='green', template='pool')
    url = base+'services/'
    for extra in ({'template': None}, {'url': 'https://not-allowed.test'}, {'operation': 'route_change'}):
        assert s.client.post(url+'preview', headers=headers, json=dict(body, **extra)).status_code == 422
    assert s.client.post(url+'preview', headers=headers, json=body).status_code == 200
    body['plan_id'] = 'c'*64
    for stage in ('apply', 'confirm'):
        assert s.client.post(url+stage, headers=headers, json=body).status_code == 422
        assert s.client.post(url+stage, headers=headers, json=dict(body, confirmed=True)).status_code == 200
    assert calls == ['host_route_templates', 'host_preview', 'host_apply', 'host_confirm']


@pytest.mark.parametrize('ui_app', ['managed_provider'], indirect=True)
def test_routes_are_read_only_and_recheck_the_calling_session(resource_ui, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    from components.system_runtime.managed_services import validate_request
    s = resource_ui
    url = s.resource_url.replace('resources/inspect', 'host/routes')
    headers = {'Authorization': 'Bearer ' + s.token}
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body['request_id'] = 'f'*32
    calls = []

    def exchange(self, payload):
        validate_request(payload)
        assert payload['module_id'] == s.validated.manifest.module_id and payload['action'] == 'host_routes'
        calls.append(payload['service'])
        if payload['service']:
            with s.engine.begin() as db:
                db.execute(update(UserSession).where(UserSession.user_id == 1).values(is_active=False))
        return {'request_id': payload['request_id'], 'routes': []}

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', exchange)
    assert s.client.post(url, json=body).status_code in {401, 403}
    for extra in ({'service': '../x'}, {'operation': 'route_change'}, {'profile': 'active'},
                  {'module_id': 'org.other'}, {'built_ui_sha256': 'e'*64}):
        assert s.client.post(url, headers=headers, json=dict(body, **extra)).status_code in {403, 409, 422}
    response = s.client.post(url, headers=headers, json=body)
    assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
    assert s.client.post(url, headers=headers, json=dict(body, service='third')).status_code in {401, 403}
    assert calls == [None, 'third']


@pytest.mark.parametrize('ui_app', ['managed_provider'], indirect=True)
def test_provider_is_separate_from_mutations_and_rechecks_confirmation(resource_ui, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    from components.system_runtime.managed_services import validate_request
    s = resource_ui
    url = s.resource_url.replace('resources/inspect', 'host/services/')
    headers = {'Authorization': 'Bearer ' + s.token}
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body.update(service='sample', operation='provider', request_id='e'*32)
    calls = []

    def exchange(self, payload):
        validate_request(payload)
        calls.append(payload['action'])
        return {'request_id': payload['request_id']}

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', exchange)
    assert s.client.post(url+'provider', headers=headers, json=body).status_code == 200
    change = dict(body, operation='tunnel_connect', profile='green', plan_id='a'*64, confirmed=True)
    for stage, extra in [('confirm', {'confirmed': False}), ('confirm', {'plan_id': None}),
                         ('confirm', {'operation': 'dns_change'}), ('confirm', {'token': 'forbidden'}),
                         ('provider', {}), ('confirm', {'service': '../sample'})]:
        assert s.client.post(url+stage, headers=headers, json=dict(change, **extra)).status_code in {403, 422}
    assert s.client.post(url+'confirm', headers=headers, json=change).status_code == 200
    with s.engine.begin() as db:
        db.execute(update(UserSession).where(UserSession.user_id == 1).values(is_active=False))
    assert s.client.post(url+'confirm', headers=headers, json=change).status_code in {401, 403}
    assert calls == ['host_provider', 'host_confirm']


@pytest.mark.parametrize('ui_app', ['managed_security'], indirect=True)
def test_web_staging_requires_admin_binding_and_encrypted_confirmation(resource_ui, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    from components.system_runtime.managed_services import validate_request
    s = resource_ui
    url = s.resource_url.replace('resources/inspect', 'host/credential/')
    headers = {'Authorization': 'Bearer ' + s.token}
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body.update(service='sample', request_id='e'*32)
    calls = []

    def handle(self, payload):
        validate_request(payload)
        calls.append(payload)
        return {'request_id': payload['request_id']}

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', handle)
    for step in ('prepare', 'stage'):
        invalid = s.client.post(url+step, headers=headers, json=dict(body, token='never-echo-me'))
        assert invalid.status_code == 422 and 'never-echo-me' not in invalid.text
    assert s.client.post(url+'prepare', headers={'Authorization': 'Bearer '+s.user_token},
                         json=body).status_code in {401, 403}
    assert s.client.post(url+'prepare', headers=headers, json=dict(body, built_ui_sha256='0'*64)).status_code in {403, 409}
    stage = dict(body, wrapped='a'*768, challenge='b'*64, expires_at=2000000000, confirmed=True)
    assert s.client.post(url+'stage', headers=headers, json=dict(stage, confirmed=False)).status_code == 422
    assert calls == []
    assert s.client.post(url+'prepare', headers=headers, json=body).status_code == 200
    sent = s.client.post(url+'stage', headers=headers, json=stage)
    assert sent.status_code == 200 and sent.headers['cache-control'] == 'no-store'
    assert [c['action'] for c in calls] == ['host_prepare_credential', 'host_stage_credential']
    assert calls[0]['binding'] == calls[1]['binding']
    with s.engine.begin() as db:
        db.execute(update(UserSession).where(UserSession.user_id == 1).values(is_active=False))
    assert s.client.post(url+'stage', headers=headers, json=stage).status_code in {401, 403}
    assert len(calls) == 2


@pytest.mark.parametrize('ui_app', ['managed_security'], indirect=True)
def test_security_read_is_separate_and_rechecks_revocation(resource_ui, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    from components.system_runtime.managed_services import validate_request
    s = resource_ui
    url = s.resource_url.replace('resources/inspect', 'host/services/')
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body.update(service='sample', operation='security', request_id='e'*32)
    calls = []

    def observe(self, payload):
        validate_request(payload)
        assert payload['action'] == 'host_security'
        calls.append(payload)
        if len(calls) == 2:
            with s.engine.begin() as db:
                db.execute(update(UserSession).where(UserSession.user_id == 1).values(is_active=False))
        return {'token_pending': False}

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', observe)
    for token, stage, extra in (
        (s.user_token, 'security', {}), (s.token, 'security', {'operation': 'token_activate'}),
        (s.token, 'preview', {}), (s.token, 'preview', {'operation': 'tls_issue', 'dns_name': 'external.org'}),
        (s.token, 'security', {'token': 'forbidden'}), (s.token, 'security', {'built_ui_sha256': 'c'*64}),
    ):
        result = s.client.post(url + stage, headers={'Authorization': 'Bearer ' + token}, json=dict(body, **extra))
        assert result.status_code in {401, 403, 409, 422}
    assert not calls
    headers = {'Authorization': 'Bearer ' + s.token}
    assert s.client.post(url+'security', headers=headers, json=body).status_code == 200
    assert s.client.post(url+'security', headers=headers, json=body).status_code in {401, 403}


@pytest.mark.parametrize('ui_app', ['managed_lifecycle'], indirect=True)
def test_managed_service_rechecks_session_after_helper_response(resource_ui, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    s = resource_ui

    def revoke(self, payload):
        assert payload['action'] == 'host_preview' and payload['operation'] == 'restart'
        with s.engine.begin() as db:
            db.execute(update(UserSession).where(UserSession.user_id == 1).values(is_active=False))
        return {'plan_id': 'never-return'}

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', revoke)
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    result = s.client.post(s.resource_url.replace('resources/inspect', 'host/services/preview'),
        headers={'Authorization': 'Bearer ' + s.token},
        json=dict(body, service='demo', operation='restart', request_id='b' * 32))
    assert result.status_code in {401, 403} and 'never-return' not in result.text


@pytest.mark.parametrize('ui_app', ['managed_service'], indirect=True)
def test_managed_service_needs_exact_actor_action_build_and_confirmation(resource_ui, monkeypatch):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    s = resource_ui
    url = s.resource_url.replace('resources/inspect', 'host/services/')
    headers = {'Authorization': 'Bearer ' + s.token}
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    body.update(service='demo', operation='install', request_id='e' * 32)
    query = {k: v for k, v in body.items() if k not in ('operation', 'service')}
    assert s.client.post(url.replace('services/', 'routes'), headers=headers, json=query).status_code == 403
    calls = []

    def send(self, payload):
        from components.system_runtime.managed_services import validate_request
        validate_request(payload)
        calls.append(payload)
        return {'request_id': body['request_id'], 'status': 'applied'}

    monkeypatch.setattr(UpdateHelperClient, 'managed_service', send)
    for token, extra, stage in (
        (s.user_token, {}, 'preview'), (s.token, {'operation': 'restart'}, 'preview'),
        (s.token, {'operation': 'security'}, 'security'), (s.token, {'operation': 'tls_issue'}, 'preview'),
        (s.token, {'operation': 'configure'}, 'preview'), (s.token, {'service': '../demo'}, 'preview'),
        (s.token, {'built_ui_sha256': 'c' * 64}, 'preview'), (s.token, {'command': 'status'}, 'preview'),
        (s.token, {'plan_id': 'a' * 64}, 'apply'), (s.token, {'confirmed': True}, 'apply'),
    ):
        result = s.client.post(url + stage, headers={'Authorization': 'Bearer ' + token}, json={**body, **extra})
        assert result.status_code in {401, 403, 409, 422}, result.text
    assert not calls
    assert s.client.post(url + 'preview', headers=headers, json=body).status_code == 200
    assert s.client.post(url + 'apply', headers=headers, json=dict(body, confirmed=True, plan_id='a'*64)).status_code == 200
    assert s.client.post(url + 'receipt', headers=headers, json=body).status_code == 200
    assert [p['action'] for p in calls] == ['host_preview', 'host_apply', 'host_receipt']
    assert len({p['binding'] for p in calls}) == 1 and s.token not in str(calls)
    with s.engine.begin() as db:
        db.execute(update(UserSession).where(UserSession.user_id == 1).values(is_active=False))
    assert s.client.post(url + 'apply', headers=headers, json=dict(body, confirmed=True, plan_id='a'*64)).status_code in {401, 403}
    assert len(calls) == 3


@pytest.mark.parametrize('ui_app', ['inventory'], indirect=True)
@pytest.mark.parametrize('case', ['ok', 'anonymous', 'user', 'build', 'source', 'extra', 'revoked', 'busy'])
def test_host_inventory_admission_and_revocation(resource_ui, monkeypatch, case):
    from backend.applications.management import host_inventory
    s = resource_ui
    calls = []

    def observe():
        calls.append(True)
        if case == 'revoked':
            with s.engine.begin() as db:
                db.execute(update(UserSession).where(UserSession.user_id == 1).values(is_active=False))
        return None if case == 'busy' else {'revision': 'probe-result'}

    monkeypatch.setattr(host_inventory, 'observe', observe)
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    if case == 'source':
        body['artifact_sha256'] = 'f' * 64
    if case == 'build':
        body['built_ui_sha256'] = 'f' * 64
    if case == 'extra':
        body['unit'] = 'arbitrary.service'
    token = s.user_token if case == 'user' else s.token
    headers = {} if case == 'anonymous' else {'Authorization': 'Bearer ' + token}
    result = s.client.post(s.resource_url.replace('resources/inspect', 'host/inventory'),
                           headers=headers, json=body)
    assert len(calls) == int(case in ('ok', 'revoked', 'busy'))
    if case == 'ok':
        assert result.status_code == 200 and result.json() == {'revision': 'probe-result'}
        assert result.headers['cache-control'] == 'no-store'
    else:
        assert result.status_code in ({503} if case == 'busy' else {401, 403, 404, 409, 422})
        assert 'probe-result' not in result.text


@pytest.mark.parametrize('ui_app', ['administration_resources'], indirect=True)
def test_resource_inspection_does_not_grant_host_inventory(resource_ui, monkeypatch):
    from backend.applications.management import host_inventory
    monkeypatch.setattr(host_inventory, 'observe', lambda: pytest.fail('Undeclared probe'))
    s = resource_ui
    body = {k: v for k, v in s.resource_body.items() if k != 'scopes'}
    result = s.client.post(s.resource_url.replace('resources/inspect', 'host/inventory'),
                           headers={'Authorization': 'Bearer ' + s.token}, json=body)
    assert result.status_code == 403
