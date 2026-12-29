"""Local-only live nginx exercise; transport authentication is tested separately."""
import http.client
import json
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time

import pytest

from components.system_runtime import route_publisher as pub
from components.system_runtime.tests.test_managed_access import (
    access, guarded, host, provider, publication, request, routes,
)

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux peers')


@pytest.fixture(params=[False, True], ids=['original', 'lifecycle'])
def edge(guarded, request):
    if not shutil.which('nginx') or not shutil.which('openssl'):
        pytest.skip('requires nginx and openssl')
    with tempfile.TemporaryDirectory(prefix='cap27-', dir='/tmp') as tmp:
        root = Path(tmp)
        for folder in ('hosts', 'versions', 'history'):
            (root / folder).mkdir()
        origins = {k: str(root / (k + '.sock')) for k in ('blue', 'green')}
        domains = [dict(domain='example.org', apex=True, subdomains=True)]
        guarded.manifest['guard']['operation'] = 'route_change'
        base = {k: v for k, v in guarded.manifest.items() if k not in ('default', 'profiles')}
        base['origins'] = {'demo': dict(kind='application', module='org.example.test', package=5,
                                       socket=str(root / 'demo.sock'), health=host._sha(b'demo'))}
        base['allow']['org.example.test'].append('destination_add')
        if request.param:
            base.pop('check')
            base['automatic'] = dict(count=1, applications=True, local_ports=[], lan_ports=[], networks=[])
            base['allow']['org.example.test'].append('destination_retire')
            bank = host.STATE / '.destinations' / 'sample'
            bank.mkdir(mode=0o750, parents=True)
            (bank / 'bindings.json').write_bytes(b'{}')
            (host.STATE / '.journal' / '.created-routes').write_bytes(b'{}')
        files, locations = pub.render(root, origins, domains, base, publisher='sample')
        guarded.manifest = json.loads(files['provider.json'])
        for key, data in files.items():
            (guarded.source / key).write_bytes(data)
        (guarded.dest / 'current.conf').write_bytes(files['absent.conf'])
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
                        '-nodes', '-days', '1', '-subj', '/CN=example.org', '-addext',
                        'subjectAltName=DNS:example.org,DNS:*.example.org,DNS:admin.example.net',
                        '-keyout', 'key.pem', '-out', 'cert.pem'], cwd=root, check=True)
        config = root / 'nginx.conf'
        config.write_text(f"""events {{}}
http {{
    access_log off;
    client_body_temp_path body;
    proxy_temp_path proxy;
    fastcgi_temp_path fastcgi;
    uwsgi_temp_path uwsgi;
    scgi_temp_path scgi;
    ssl_certificate cert.pem;
    ssl_certificate_key key.pem;
    server {{ listen unix:{origins['blue']}; return 200 blue; }}
    server {{ listen unix:{origins['green']}; return 200 green; }}
    server {{ listen unix:{root}/demo.sock; return 200 demo; }}
    server {{ listen unix:{root}/admin.sock ssl; return 200 admin; }}
    server {{
        listen unix:{root}/edge.sock ssl;
        {locations}
    }}
}}""")
        ctx = ssl.create_default_context(cafile=str(root / 'cert.pem'))

        def fetch(address, path='/', listener='edge', sni=None):
            with socket.socket(socket.AF_UNIX) as raw:
                raw.settimeout(2)
                raw.connect(str(root / (listener + '.sock')))
                with ctx.wrap_socket(raw, server_hostname=sni or address) as channel:
                    channel.sendall(f'GET {path} HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\n\r\n'.encode())
                    with http.client.HTTPResponse(channel) as reply:
                        reply.begin()
                        return reply.status, reply.read(512)

        cmd = ['nginx', '-p', tmp + '/', '-c', str(config), '-e', 'stderr', '-g',
               'daemon off; pid nginx.pid; error_log stderr;']
        subprocess.run(cmd + ['-t'], check=True)
        with subprocess.Popen(cmd) as proc:
            try:
                for _ in range(150):
                    if (root / 'edge.sock').exists() or proc.poll() is not None:
                        break
                    time.sleep(.02)
                assert proc.poll() is None
                yield root, origins, fetch
            finally:
                proc.terminate()
                proc.wait(timeout=5)


def test_https_publish_and_restore(guarded, edge, monkeypatch, caplog):
    root, origins, fetch = edge
    e = guarded
    adapter = pub.Adapter(root, 'sample', e.manifest, host._sha(b'test-secret'))
    witness = pub.Observer(root, 'sample', e.manifest, fetch,
                           lambda: fetch('admin.example.net', '/', 'admin') == (200, b'admin'),
                           {k: host._sha(k.encode()) for k in origins})

    def exchange(name, manifest, role, payload):
        q = dict(payload, service='sample', target=manifest['guard']['target'],
                 operation='route_change', version=manifest['version'], route=manifest['_route'])
        return adapter.handle(q, b'test-secret') if role == 'adapter' else witness.handle(q)

    monkeypatch.setattr(access, '_exchange', exchange)

    def start(data):
        plan = host.handle(data, e.db)
        apply = dict(data, action='host_apply', plan_id=plan['plan_id'])
        result = host.handle(apply, e.db)
        assert result['status'] == 'pending'
        return dict(apply, action='host_confirm'), result['deadline']

    assert fetch('admin.example.net')[0] == 421
    assert fetch('example.org', sni='shop.example.org')[0] == 421
    assert fetch('example.org')[0] == 404
    enrollment = request('destination_add')
    del enrollment['profile']
    enrollment.update(action='host_destination_preview', origin='demo', destination='my-app')
    plan = host.handle(enrollment, e.db)
    assert host.handle(dict(enrollment, action='host_destination_approve', plan_id=plan['plan_id']), e.db)['status'] == 'added'
    assert fetch('example.org')[0] == 404 and fetch('app.example.org')[0] == 404
    app, _ = start(dict(publication('app.example.org', 'app'), profile='my-app'))
    assert fetch('app.example.org') == (200, b'demo')
    assert host.handle(app, e.db)['status'] == 'applied'
    assert routes(e, 'app')['profile'] == 'my-app'
    confirm, _ = start(dict(publication(), profile='blue'))
    assert fetch('example.org') == (200, b'blue')
    assert host.handle(confirm, e.db)['status'] == 'applied'
    _, deadline = start(publication('shop.example.org', 'shop'))
    assert fetch('shop.example.org') == (200, b'green')
    with monkeypatch.context() as m:
        m.setattr(host.time, 'time', lambda: deadline)
        access.poll()
    assert fetch('shop.example.org')[0] == 404
    assert fetch('example.org') == (200, b'blue')
    assert routes(e, 'front')['profile'] == 'blue'
    park = dict(request('route_change', 'absent'), service='front')
    choices = next(row for row in routes(e)['routes'] if row['service'] == 'front')['profiles']
    if host.lifecycle(e.manifest):
        assert 'absent' in {row['id'] for row in choices}
        confirm, _ = start(park)
        assert fetch('example.org')[0] == 404 and fetch('app.example.org') == (200, b'demo')
        assert host.handle(confirm, e.db)['status'] == 'applied'
        status = routes(e, 'front')
        assert status['profile'] == 'absent' and status['observer_ready']
        with pytest.raises(ValueError):
            start(publication('example.org', 'overwrite'))
        index = host.STATE / '.journal' / '.created-routes'
        original = index.read_bytes()
        index.unlink()
        with pytest.raises(ValueError):
            start(publication('example.org', 'overwrite'))
        index.write_bytes(original)
        confirm, _ = start(dict(request('route_change', 'blue'), service='front'))
        assert host.handle(confirm, e.db)['status'] == 'applied'
        assert fetch('example.org') == (200, b'blue')
        confirm, _ = start(dict(request('route_change', 'absent'), service='front'))
        # A health-path 404 alone must not confirm a still-public root.
        with monkeypatch.context() as m:
            m.setattr(witness, 'fetch', lambda address, path: (200, b'leak') if path == '/' else fetch(address, path))
            assert host.handle(confirm, e.db)['status'] == 'restored'
        assert fetch('example.org') == (200, b'blue')
    else:
        assert 'absent' not in {row['id'] for row in choices}
        with pytest.raises(ValueError):
            start(park)
    def stalled(address, path):
        if path == '/.well-known/route-health' and fetch(address)[1] == b'green':
            raise TimeoutError('private detail')
        return fetch(address, path)

    with monkeypatch.context() as m:
        m.setattr(witness, 'fetch', stalled)
        change = dict(request('route_change', 'green'), service='front')
        plan = host.handle(change, e.db)
        result = host.handle(dict(change, action='host_apply', plan_id=plan['plan_id']), e.db)
        assert result['status'] == 'restored' and fetch('example.org') == (200, b'blue')
        assert f"request={change['request_id']} failure=TimeoutError" in caplog.text
        assert 'phase=apply' in caplog.text and 'private detail' not in caplog.text
    start(dict(request('route_change', 'green'), service='front'))
    assert fetch('example.org') == (200, b'green')
    witness.fingerprints[e.manifest['profiles']['green']] = '0' * 64
    access.poll()
    assert fetch('example.org') == (200, b'blue')
    assert 'failure=fingerprint' in caplog.text and 'phase=watchdog' in caplog.text


@pytest.mark.parametrize('bad', ['http://example.org', '/run/../secret.sock', '/run/$host.sock',
                                 '/run/a.sock;deny all', '/run/a.sock\n'])
def test_only_literal_origin_sockets(bad):
    with pytest.raises(ValueError):
        pub.profiles({'example': bad})
