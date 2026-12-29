"""Clean publisher exercise: real admin API, empty directories, no system accounts or LAN."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

import pytest

from backend.tests.test_publisher_acceptance import (
    resource_ui, managed_installed, ui_app, source_installed, source_subject,
    identity, UpdateHelperClient, install_guest, serve, start_http, wait_for, RUN,
)
from components.system_runtime import publisher_setup as setup, publisher_edge as edge
from components.system_runtime import destination_listener as listener, managed_access as access
from components.system_runtime import managed_services as host, managed_security as vault
from deployment.component_store import release_mutation_lock

pytestmark = pytest.mark.skipif(sys.platform != 'linux' or getattr(os, 'geteuid', lambda: 0)() == 0,
                               reason='Non-root isolated Linux acceptance')


@pytest.fixture
def clean(tmp_path, monkeypatch):
    for attr in ('STATE', 'CATALOG', 'UNITS'):
        monkeypatch.setattr(host, attr, tmp_path / attr)
    host.UNITS.mkdir()
    for unit in setup.UNITS:
        shutil.copy(Path('deployment/systemd') / unit, host.UNITS)
        (host.UNITS / unit).chmod(0o644)
    monkeypatch.setattr(host, 'release_mutation_lock', lambda: release_mutation_lock(tmp_path / 'lock'))
    monkeypatch.setattr(setup, 'TABLE', tmp_path / 'routes' / setup.NAME)
    ids = dict(adapter=os.geteuid(), observer=os.geteuid()+1, edge=os.geteuid()+2)
    monkeypatch.setattr(setup, 'accounts', lambda: (ids, os.getegid(), os.getegid()))
    monkeypatch.setattr(setup, 'identities', lambda: ids)
    setup.provision()
    assert not (host.STATE / setup.NAME).exists()
    assert not host._created(require_index=True)
    return host.STATE / setup.NAME


@pytest.fixture
def published(clean, resource_ui, monkeypatch):
    s = resource_ui
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp, ExitStack() as stack:
        root = Path(tmp)
        install_guest(s, root, stack, monkeypatch)
        start_http(stack, monkeypatch)
        # The UI fixture replaces subprocess.run with a compiler double. Execute
        # the generated selector checker, not that compiler, for every admission.
        monkeypatch.setattr(host, 'subprocess', SimpleNamespace(
            run=RUN, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError))
        peers = stack.enter_context(ExitStack())
        monkeypatch.setattr(access, '_worker', SimpleNamespace(is_alive=lambda: True))
        monkeypatch.setattr(host, '_status', lambda name: ('active', '1'*32))
        monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(clean))
        monkeypatch.setattr(edge, 'ADDRESS', ('127.0.0.1', 0))
        monkeypatch.setattr(setup, 'slots_ready', lambda m: all((root / k).is_socket() for k in m['origins']))
        # Lab runs without root: use the same validated state with the invoking UID.
        monkeypatch.setattr(listener, 'binding', lambda name, slot, policy: next(
            v['source'] for v in setup.pool.bindings(name).values()
            if v['origin'] == slot and not setup.pool.retired(v)))
        read = listener.network.read
        monkeypatch.setattr(listener.network, 'read', lambda name, policy, **kw: read(name, policy))

        def restart(*args):
            if args:
                assert args == ('start', '--', *setup.UNITS)
            peers.close()
            manifest = host._object(clean / 'provider.json')
            server = edge.create_server()
            monkeypatch.setattr(edge, 'ADDRESS', server.server_address)
            for slot, row in manifest['origins'].items():
                path = root / slot
                path.unlink(missing_ok=True)
                sock = listener.Listener(str(path), listener.Handler, client=None, bind_and_activate=False)
                sock.publisher, sock.slot, sock.manifest = setup.NAME, slot, manifest
                sock.runtime, sock.edge_uid = root / 'public.sock', os.geteuid()
                sock.socket.bind(str(path))
                sock.server_activate()
                serve(sock, peers)
                server.slots[host._sha(host._json(row))] = str(path)
            serve(server, peers)
            adapter = edge.rp.Adapter(setup.TABLE, setup.NAME, manifest, (clean / 'credential.sha').read_text())
            observer = edge.rp.Observer(setup.TABLE, setup.NAME, manifest, edge.fetch, lambda: True,
                                         {'welcome': host._sha(setup.WELCOME)})

            def exchange(name, scoped, role, payload):
                packet = dict(payload, service=setup.NAME, target='device-edge', operation='route_change',
                              version=manifest['version'], route=scoped['_route'])
                if role == 'observer':
                    return observer.handle(packet)
                folder, sealed = access._credential(setup.NAME)
                token = vault.Fernet(vault._private(folder / 'seal.key')).decrypt(sealed.encode()).split(b'\0', 2)[2]
                return adapter.handle(packet, token)
            monkeypatch.setattr(access, '_exchange', exchange)
        monkeypatch.setattr(host, '_systemctl', restart)

        def dispatch(self, payload, expected_status):
            assert expected_status == 'observed'
            try:
                return {'host': host.handle(payload, Path(s.engine.url.database))}
            except OSError as exc:
                from components.system_runtime.update_helper_client import UpdateHelperError
                raise UpdateHelperError('Unavailable') from exc
        monkeypatch.setattr(UpdateHelperClient, '_request', dispatch)

        def post(path, body, admin=True):
            endpoint = s.resource_url.replace('resources/inspect', 'host/' + path)
            request = dict(body, artifact_sha256=s.validated.sha256, built_ui_sha256=s.build.built_ui_sha256)
            return s.client.post(endpoint, headers={'Authorization': 'Bearer ' + (s.token if admin else s.user_token)},
                                 json=request)

        yield post, restart


@pytest.mark.parametrize('ui_app', ['publisher_acceptance'], indirect=True)
def test_first_publisher(published, clean):
    post, restart = published
    base = dict(service=setup.NAME, request_id=identity(), hostname='example.org',
                endpoints=[dict(kind='local', port=9100), dict(kind='lan', ip='192.168.10.12', port=9101)])
    preview, approve = 'publisher-setup/preview', 'publisher-setup/approve'
    assert post(preview, base, False).status_code == 403
    for target in [dict(kind='local', port=8080), dict(kind='lan', ip='8.8.8.8', port=80)]:
        assert post(preview, dict(base, endpoints=[target])).status_code == 409
    assert post('route-publishers', dict(request_id=identity())).json()['routes'] == []
    plan = post(preview, base)
    assert plan.status_code == 200 and not clean.exists(), plan.text
    apply = dict(base, confirmed=True, plan_id=plan.json()['plan_id'])
    assert post(approve, dict(apply, hostname='other.example.org')).status_code == 409
    assert post(approve, apply, False).status_code == 403
    assert not clean.exists()
    assert post(approve, apply).status_code == 200
    assert edge.fetch('example.org', '/')[0] == 404
    assert post('route-publishers', dict(request_id=identity())).json()['routes'][0]['service'] == setup.NAME
    opts = post('destinations/options', dict(service=setup.NAME, operation='destination_policy', request_id=identity()))
    assert [row['enabled'] for row in opts.json()['entries']] == [False, False]
    assert post(preview, dict(base, hostname='other.example.org')).status_code == 409
    before = host._read(clean / 'edge.key')
    setup.provision()
    assert post(approve, apply).status_code == 409
    second = post(preview, base).json()['plan_id']
    assert post(approve, dict(apply, plan_id=second)).status_code == 200
    assert host._read(clean / 'edge.key') == before


@pytest.mark.parametrize('ui_app', ['publisher_acceptance'], indirect=True)
def test_switch_away_from_offline_slot(published, monkeypatch):
    post, restart = published
    address = 'example.org'
    source = dict(kind='lan', ip='192.168.10.12', port=9101)

    def apply(path, step, **data):
        body = dict(request_id=identity(), **data)
        plan = post(path + '/preview', body)
        assert plan.status_code == 200, plan.text
        approved = dict(body, confirmed=True, plan_id=plan.json()['plan_id'])
        result = post(path + '/' + step, approved)
        assert result.status_code == 200, result.text
        return approved, result.json()['status']

    def change(profile, **fields):
        return apply('services', 'apply', service='front', profile=profile,
                     operation='route_publish' if fields else 'route_change', **fields)

    def confirm(body):
        return post('services/confirm', body).json()['status']

    def observed():
        return post('routes', dict(request_id=identity(), service='front')).json()['observer_ready']

    apply('publisher-setup', 'approve', service=setup.NAME, hostname=address, endpoints=[source])
    apply('destinations', 'approve', service=setup.NAME, operation='destination_policy', source=source, enabled=True)
    apply('destinations', 'approve', service=setup.NAME, operation='destination_define',
          source=source, origin='auto-1', destination='display')
    publish, status = change('display', template=setup.NAME, hostname=address)
    assert status == 'pending' and confirm(publish) == 'applied'
    assert edge.fetch(address, '/') == (200, b'screen')
    restart()
    page = listener.page

    def down(target):
        raise TimeoutError

    monkeypatch.setattr(listener, 'page', down)
    assert edge.fetch(address, '/')[0] == 503
    assert edge.fetch(address, listener.HEALTH) == (503, setup.pool.unavailable(setup.NAME, 'auto-1'))
    assert observed()
    with monkeypatch.context() as m:
        for marker in (b'', setup.pool.unavailable(setup.NAME, 'auto-2')):
            m.setattr(listener.pool, 'unavailable', lambda *args: marker)
            # The observer captured the original markers at startup.
            assert not observed()
    pending, status = change('welcome')
    assert status == 'pending'
    with monkeypatch.context() as m:
        m.setattr(access, '_valid', lambda record: False)
        access.poll()
    assert observed() and edge.fetch(address, '/')[0] == 503
    retry, status = change('welcome')
    assert status == 'pending' and confirm(retry) == 'applied'
    assert edge.fetch(address, '/') == (200, setup.WELCOME)
    assert change('display')[1] == 'restored'
    monkeypatch.setattr(listener, 'page', page)
    pending, status = change('display')
    assert status == 'pending'
    monkeypatch.setattr(listener, 'page', down)
    assert confirm(pending) == 'restored'
    assert edge.fetch(address, '/') == (200, setup.WELCOME)


@pytest.mark.parametrize('ui_app', ['publisher_acceptance'], indirect=True)
def test_route_health_slow_and_stalled(published, monkeypatch):
    post, _ = published
    base = dict(service=setup.NAME, request_id=identity(), hostname='example.org', endpoints=[])
    plan = post('publisher-setup/preview', base)
    assert plan.status_code == 200
    assert post('publisher-setup/approve', dict(base, confirmed=True,
                plan_id=plan.json()['plan_id'])).status_code == 200
    release = threading.Event()
    delay = 2.2  # Longer than both former limits, still a valid page.

    def serve_health(handler):
        if not release.wait(delay):
            handler.respond(200, b'ready')

    monkeypatch.setattr(edge.Request, 'serve', serve_health)
    try:
        assert edge.fetch('example.org', listener.HEALTH) == (200, b'ready')
        delay = host.ROUTE_PROOF_SECONDS + 1
        with pytest.raises(TimeoutError):
            edge.fetch('example.org', listener.HEALTH)
    finally:
        release.set()


@pytest.mark.skipif(not os.environ.get('THREE_MM_G43_DIR'), reason='Requires the independent UI driver')
@pytest.mark.parametrize('ui_app', ['publisher_acceptance'], indirect=True)
def test_empty_to_gateway(published, monkeypatch):
    post, restart = published
    channel = Path(os.environ['THREE_MM_G43_DIR'])
    assert channel.is_dir() and not channel.is_symlink() and not list(channel.iterdir())
    journal = host.STATE / '.journal'
    marker = journal / '.guard'
    checks = []

    def check(profile):
        assert edge.fetch('example.org', '/admin')[0] == 404
        if profile == 'shop':
            assert edge.fetch('example.org', '/')[0] == 302
            assert b'No saved draft.' in edge.fetch('example.org', '/demo-guest')[1]
        else:
            assert edge.fetch('example.org', '/') == (200, profile.encode())

    print('READY', flush=True)
    for n in range(1, 150):
        path = channel / f'{n}.req'
        wait_for(path.exists, 100 if n == 1 else 40)
        assert not path.is_symlink() and path.stat().st_size < 16384
        message = json.loads(path.read_bytes())
        route, body = message['path'], message['body']
        result = dict(status=200, data=dict(ok=True))
        if route == '@check':
            check(body['profile'])
            checks.append(body['profile'])
        elif route == '@restart':
            assert not marker.exists()
            restart()
            check('screen')
            checks.append('restart')
        elif route == '@rollback':
            check('clock')
            receipt = journal / marker.read_text()
            with monkeypatch.context() as patch:
                patch.setattr(access, '_generation', 'restarted')
                access.poll()
            assert host._object(receipt)['result']['status'] == 'restored'
            check('screen')
            checks.append('rollback')
        elif route == '@done':
            assert checks == ['shop', 'clock', 'screen', 'restart', 'rollback']
            assert not marker.exists()
            check('screen')
        else:
            assert route.startswith('/ui-host/gateway/host/')
            action = route.removeprefix('/ui-host/gateway/host/')
            assert action in ('routes', 'route-templates', 'route-publishers') or action.startswith(
                ('publisher-setup/', 'destinations/', 'services/'))
            response = post(action, body)
            result = dict(status=response.status_code, data=response.json() if response.status_code == 200 else {})
            if response.status_code != 200:
                print(action, response.status_code, flush=True)
        tmp = channel / f'{n}.tmp-core'
        with tmp.open('x') as out:
            json.dump(result, out)
        tmp.rename(channel / f'{n}.res')
        if route == '@done':
            print('exchanges', n, flush=True)
            return
    pytest.fail('UI scenario did not finish')
