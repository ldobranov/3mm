"""Isolated publisher acceptance. No remote hosts, installed services or device credentials."""
from contextlib import ExitStack, contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
from threading import Thread
import time
from types import SimpleNamespace
import zipfile

import pytest
from sqlalchemy.orm import Session, sessionmaker

from backend import database
from backend.applications.management import consent
from backend.artifacts.packages import validate_module_package
from backend.db.module import ApplicationExtensionInstallation as Installation, ModulePackage
from backend.tests.test_application_authority_management import identity, source_installed, source_subject
from backend.tests.test_application_public_forms import launch_host, stop_host, public_surface
from backend.tests.test_application_resource_discovery import resource_ui
from backend.tests.test_application_ui_authority import managed_installed, ui_app
from components.system_runtime import destination_listener as listener
from components.system_runtime.tests.test_managed_access import access, guarded, host, provider
from components.system_runtime.update_helper_client import UpdateHelperClient, UpdateHelperError
from deployment import prepare_publisher as kit
from deployment.tests.test_prepare_publisher import spec
from tools.build_public_form_reference import build_package

pytestmark = pytest.mark.skipif(sys.platform != 'linux' or getattr(os, 'geteuid', lambda: 0)() == 0,
                               reason='Non-root Linux test with nginx and Unix sockets')
RUN = subprocess.run


def install_guest(s, root, cleanup, monkeypatch):
    """Second package, separate instance and sealed public-form consent."""
    monkeypatch.setattr(database, 'SessionLocal', sessionmaker(bind=s.engine))
    blob = build_package(guest=True)
    package = validate_module_package(blob)
    app = package.application_extension
    archive = s.root / 'modules' / (package.sha256 + '.zip')
    archive.write_bytes(blob)
    instance_id = 'e'*24
    instance = root / instance_id
    release = instance / 'releases' / package.sha256
    release.mkdir(parents=True)
    (instance / 'run').mkdir()
    keys = root / 'keys'
    keys.mkdir()
    (keys / (instance_id + '.key')).write_bytes(os.urandom(32))
    wheel = Path(app.service.artifact).name
    with zipfile.ZipFile(archive) as zipped:
        (release / wheel).write_bytes(zipped.read(app.service.artifact))
    (instance / 'active.json').write_text(json.dumps(dict(instance_id=instance_id, module_id=app.module_id,
        version=app.version, sha256=package.sha256, wheel=wheel, entrypoint=app.service.entrypoint,
        storage=app.storage.model_dump(mode='json'), configuration={},
        operations=[op.model_dump(mode='json') for op in app.operations])))
    path = instance / 'run/service.sock'
    with Session(s.engine) as db, db.begin():
        row = ModulePackage(module_id=app.module_id, version=app.version, manifest=package.manifest.model_dump(mode='json'),
                            sha256=package.sha256, size_bytes=len(blob), file_path=str(archive), registrations=[])
        db.add(row)
        db.flush()
        target = Installation(module_id=app.module_id, module_package_id=row.id, instance_id=instance_id,
                              active_version=app.version, status='active', enabled=True, socket_path=str(path), configuration={})
        db.add(target)
        db.flush()
        ident = target.id
    child = launch_host(instance_id, root, keys, cleanup.enter_context((root / 'guest.log').open('w')))
    cleanup.callback(stop_host, child)
    wait_for(path.exists)
    cleanup.enter_context(public_surface(root, keys, guest_forms=True))
    plan = consent.preview(s.manager, ident, actor_token=s.token, request_id=identity())
    grant = consent.allow(s.manager, ident, actor_token=s.token, request_id=identity(), preview_id=plan['preview_id'],
                         expected_revision=plan['revision'], fingerprint=plan['fingerprint'], scopes=plan['selected_scopes'],
                         user_permissions=plan['selected_user_permissions'], accept_native_code=True, enable_public_form=True)
    assert grant['effective']


def wait_for(predicate, seconds=15):
    until = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < until, 'Timed out waiting for isolated peer'
        time.sleep(.025)


def serve(server, cleanup):
    thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
    thread.start()
    cleanup.callback(server.server_close)
    cleanup.callback(thread.join, 2)
    cleanup.callback(server.shutdown)


def start_http(cleanup, monkeypatch):
    # The transport substitutes only the two exact test endpoints after the normal
    # address/port and live policy checks. No sockets to a physical LAN.
    ports = {}
    seen = []
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers))
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain')
            self.send_header('Set-Cookie', 'private=upstream')
            self.end_headers()
            self.wfile.write(self.server.label)
        def log_message(self, *args):
            pass

    for pair, name in [(('127.0.0.1', 9100), b'clock'), (('192.168.10.12', 9101), b'screen')]:
        service = HTTPServer(('127.0.0.1', 0), Page)
        service.label = name
        ports[pair] = service.server_port
        serve(service, cleanup)

    def connect(ip, port, timeout):
        return http.client.HTTPConnection('127.0.0.1', ports[ip, port], timeout=timeout)
    transport = SimpleNamespace(HTTPConnection=connect, HTTPException=http.client.HTTPException)
    monkeypatch.setattr(listener, 'http', SimpleNamespace(client=transport))
    return seen



@contextmanager
def edge(root, manifest, config):
    """Restartable adapter, observer, listeners and nginx. Only Unix sockets."""
    with ExitStack() as cleanup:
        for slot in manifest['origins']:
            path = root / (slot + '.sock')
            path.unlink(missing_ok=True)
            server = listener.Listener(str(path), listener.Handler, client=None, bind_and_activate=False)
            server.publisher, server.slot, server.manifest = 'sample', slot, manifest
            server.runtime = root / 'public.sock'
            server.edge_uid = os.geteuid()
            server.socket.bind(str(path))
            server.server_activate()
            serve(server, cleanup)
        sock = root / 'edge.sock'
        sock.unlink(missing_ok=True)
        cmd = ['nginx', '-p', str(root) + '/', '-c', str(config), '-e', 'stderr', '-g',
               'daemon off; pid nginx.pid; error_log stderr;']
        proc = subprocess.Popen(cmd)
        cleanup.callback(proc.wait, 5)
        cleanup.callback(proc.terminate)
        wait_for(sock.exists)
        ctx = ssl.create_default_context(cafile=str(root / 'cert.pem'))

        def fetch(address, path, *, admin=False, probe=False, cookie=''):
            assert address in ('example.org', 'admin.example.net')
            with socket.socket(socket.AF_UNIX) as raw:
                raw.settimeout(8)
                raw.connect(str(root / 'admin.sock' if admin else sock))
                with ctx.wrap_socket(raw, server_hostname=address) as channel:
                    cookies = 'admin=canary' + ('; ' + cookie if cookie else '')
                    extras = f'Cookie: {cookies}\r\nAuthorization: Bearer canary\r\n' if probe else ''
                    channel.sendall(f'GET {path} HTTP/1.1\r\nHost: {address}\r\n{extras}Connection: close\r\n\r\n'.encode())
                    with http.client.HTTPResponse(channel) as reply:
                        reply.begin()
                        body = reply.read(32768)
                        if probe:
                            return reply.status, reply.headers, body
                        return reply.status, body
        adapter = kit.publisher.Adapter(root / 'bundle/routes', 'sample', manifest, host._sha(b'test-secret'))
        observer = kit.publisher.Observer(root / 'bundle/routes', 'sample', manifest, fetch,
            lambda: fetch('admin.example.net', '/', admin=True) == (200, b'admin-only'), {'blue': host._sha(b'blue')})

        def exchange(name, scoped, role, payload):
            packet = dict(payload, service='sample', target=manifest['guard']['target'], operation='route_change',
                          version=manifest['version'], route=scoped['_route'])
            return adapter.handle(packet, b'test-secret') if role == 'adapter' else observer.handle(packet)
        yield fetch, exchange


def configure(root, spec, env, module, monkeypatch):
    spec.update(module=module, slots=3, domains=[dict(domain='example.org', apex=True, subdomains=False)])
    original = root / 'applications-only'
    digest = kit.prepare(spec, original)
    spec.update(lifecycle=True, network_access=dict(networks=['192.168.10.0/24'],
        endpoints=[dict(kind='local', port=9100), dict(kind='lan', ip='192.168.10.12', port=9101)]))
    bundle = root / 'bundle'
    kit.upgrade(spec, original, bundle, digest)
    for path in (bundle / 'catalog').iterdir():
        shutil.copy(path, env.source / path.name)
    (env.dest / 'current.conf').write_bytes((env.source / 'absent.conf').read_bytes())
    bank = host.STATE / '.destinations' / 'sample'
    bank.mkdir(parents=True, mode=0o750)
    for key in (kit.BINDINGS, kit.NETWORK):
        shutil.copy(bundle / key, bank / Path(key).name)
    shutil.copy(bundle / kit.INDEX, host.STATE / '.journal/.created-routes')
    # Non-root lab: both reads use the invoking UID's trusted store, not /var/lib.
    def binding(name, slot, policy):
        row, = (r for r in kit.pool.bindings(name).values() if r['origin'] == slot)
        host._require(not kit.pool.retired(row) and row['digest'] == host._sha(host._json(kit.pool.slots(name, policy)[slot])))
        return row['source']
    monkeypatch.setattr(listener, 'binding', binding)
    read = kit.network.read
    monkeypatch.setattr(kit.network, 'read', lambda name, policy, **kw: read(name, policy))
    locations = (bundle / 'edge.locations').read_text().replace('/var/lib/3mm-routes/sample', str(bundle / 'routes'))
    locations = locations.replace('/run/3mm-destinations/sample/', str(root) + '/')
    RUN(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
         '-nodes', '-days', '1', '-subj', '/CN=example.org', '-addext',
         'subjectAltName=DNS:example.org,DNS:admin.example.net', '-keyout', 'key.pem', '-out', 'cert.pem'],
        cwd=root, check=True, capture_output=True)
    config = root / 'nginx.conf'
    config.write_text(f"""events {{}}
http {{
    access_log off;
    client_body_temp_path body; proxy_temp_path proxy;
    fastcgi_temp_path fastcgi; uwsgi_temp_path uwsgi; scgi_temp_path scgi;
    ssl_certificate cert.pem; ssl_certificate_key key.pem;
    server {{ listen unix:{root}/admin.sock ssl; return 200 admin-only; }}
    server {{ listen unix:{root}/edge.sock ssl;
        {locations}
    }}
}}""")
    return config



@pytest.mark.skipif(not os.environ.get('THREE_MM_G4_DIR'), reason='External publisher UI acceptance driver required')
@pytest.mark.parametrize('ui_app', ['publisher_acceptance'], indirect=True)
def test_publisher_interface(resource_ui, guarded, spec, monkeypatch):
    channel = Path(os.environ['THREE_MM_G4_DIR'])
    assert channel.is_dir() and not channel.is_symlink() and not list(channel.iterdir())
    s = resource_ui
    with tempfile.TemporaryDirectory(prefix='g4-', dir='/tmp') as tmp, ExitStack() as cleanup:
        root = Path(tmp)
        install_guest(s, root, cleanup, monkeypatch)
        config = configure(root, spec, guarded, s.validated.manifest.module_id, monkeypatch)
        seen = start_http(cleanup, monkeypatch)
        peers = cleanup.enter_context(ExitStack())

        def restart():
            peers.close()
            manifest = kit.read_json(guarded.source / 'provider.json')
            fetch, exchange = peers.enter_context(edge(root, manifest, config))
            monkeypatch.setattr(access, '_exchange', exchange)
            return fetch

        fetch = restart()
        helper_calls = []
        def dispatch(self, payload, expected_status):
            assert expected_status == 'observed'
            assert payload['operation'] in ('provider', 'route_change', 'route_publish', 'destination_policy',
                                            'destination_add', 'destination_define', 'destination_retire')
            helper_calls.append(payload['action'])
            try:
                return {'host': host.handle(payload, Path(s.engine.url.database))}
            except (OSError, KeyError) as error:
                # The real socket transport reports a missing provider as unavailable.
                raise UpdateHelperError('Isolated provider unavailable') from error
        monkeypatch.setattr(UpdateHelperClient, '_request', dispatch)

        def post(path, body, admin=True):
            endpoint = s.resource_url.replace('resources/inspect', 'host/' + path)
            request = dict(body, artifact_sha256=s.validated.sha256, built_ui_sha256=s.build.built_ui_sha256)
            res = s.client.post(endpoint, headers={'Authorization': 'Bearer ' + (s.token if admin else s.user_token)},
                                json=request)
            if res.status_code >= 400:
                print('refused', path, body.get('operation'), res.status_code, flush=True)
            return res

        base = dict(service='sample', request_id=identity(), operation='destination_policy')
        assert post('destinations/options', base, False).status_code == 403
        assert not helper_calls
        assert post('destinations/options', base).status_code == 200
        retire = dict(base, request_id=identity(), operation='destination_retire')
        assert post('destinations/options', retire).status_code == 200
        for bad in [dict(kind='local', port=9102), dict(kind='lan', ip='192.168.10.13', port=9101),
                    dict(kind='lan', ip='192.168.10.12', port=9100)]:
            denied = dict(base, request_id=identity(), source=bad, enabled=True)
            assert post('destinations/preview', denied).status_code == 409
        assert not seen and not kit.pool.bindings('sample')
        assert not kit.network.read('sample', host._manifest('sample')['automatic'])['enabled']
        opts = post('destinations/options', dict(base, operation='destination_define'))
        assert opts.status_code == 200 and opts.json()['applications'][0]['path'] == '/demo-guest'
        assert fetch('example.org', '/')[0] == 404

        # A browser can send the previous application's cookie on the same host
        # after a profile switch. Check the actual guest cookie as well as a canary.
        guest_cookie = ''

        def check(profile):
            nonlocal guest_cookie
            assert profile in ('shop', 'clock', 'screen')
            status, headers, body = fetch('example.org', '/', probe=True, cookie=guest_cookie)
            if profile == 'shop':
                assert status == 302 and headers['Location'] == '/demo-guest'
                status, headers, body = fetch('example.org', '/demo-guest', probe=True)
                assert status == 200 and b'No saved draft.' in body
                assert all(flag in headers['Set-Cookie'] for flag in ('HttpOnly', 'Secure', 'SameSite=Strict'))
                guest_cookie = headers['Set-Cookie'].partition(';')[0]
                assert guest_cookie and guest_cookie.partition('=')[2].encode() not in body
            else:
                assert guest_cookie
                assert status == 200 and body == profile.encode() and 'Set-Cookie' not in headers
                assert seen and all(p == '/' and 'Cookie' not in h and 'Authorization' not in h for p, h in seen)
            assert b'canary' not in body and 'canary' not in str(headers) and b'admin-only' not in body
            for path in ('/admin', '/gateway', '/api/v1/users', '/__3mm_component__/'):
                code, _, data = fetch('example.org', path, probe=True, cookie=guest_cookie)
                assert code == 404 and b'admin-only' not in data
            print('verified', profile, flush=True)

        print('READY', flush=True)
        checks = []
        for n in range(1, 200):
            file = channel / f'{n}.req'
            wait_for(file.exists, 100 if n == 1 else 35)
            assert not file.is_symlink() and file.stat().st_size < 16384
            message = json.loads(file.read_bytes())
            path, body = message['path'], message.get('body')
            if not path.endswith(('/options', '/list', '/routes', '/route-publishers')):
                print(n, path, flush=True)
            result = dict(status=200, data=dict(ok=True))
            if path == '@check':
                check(body['profile'])
                checks.append(body['profile'])
            elif path == '@restart':
                assert not guarded.marker.exists()
                fetch = restart()
                check('screen')
                checks.append('restart')
            elif path == '@rollback':
                assert guarded.marker.exists()
                check('clock')
                receipt = host.STATE / '.journal' / guarded.marker.read_text()
                with monkeypatch.context() as patch:
                    patch.setattr(access, '_generation', 'restarted')
                    access.poll()
                assert kit.read_json(receipt)['result']['status'] == 'restored'
                check('screen')
                checks.append('rollback')
            elif path == '@done':
                assert checks == ['shop', 'clock', 'screen', 'restart', 'rollback']
                assert not guarded.marker.exists()
                check('screen')
            else:
                assert path.startswith('/ui-host/gateway/host/')
                route = path.removeprefix('/ui-host/gateway/host/')
                assert route in ('routes', 'route-publishers', 'route-templates') or route.startswith(('destinations/', 'services/'))
                assert body['artifact_sha256'] == 'a'*64 and body['built_ui_sha256'] == 'b'*64
                res = post(route, body)
                result = dict(status=res.status_code, data=res.json() if res.status_code == 200 else {})
            temp = channel / f'{n}.tmp-core'
            with temp.open('x') as out:
                json.dump(result, out)
            temp.rename(channel / f'{n}.res')
            if path == '@done':
                return
        pytest.fail('UI scenario did not finish')
