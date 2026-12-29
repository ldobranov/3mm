"""No external connections. Use only a temporary Unix socket and a loopback fixture."""
import http.client
import json
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
from types import SimpleNamespace

import pytest

from components.system_runtime import destination_listener as listener, destination_pool as pool
from components.system_runtime import managed_services as host, route_publisher as publisher

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='SO_PEERCRED')


@pytest.fixture
def entry(monkeypatch, request):
    visits = []

    class Local(BaseHTTPRequestHandler):
        def do_GET(self):
            visits.append((self.path, self.headers))
            self.send_response(200 if len(visits) < 3 else 302)
            self.send_header('Location', 'http://127.0.0.1:8080/')
            self.send_header('Content-Type', 'text/html')
            self.send_header('Set-Cookie', 'secret=value')
            self.end_headers()
            self.wfile.write(b'display')

    with tempfile.TemporaryDirectory(dir='/tmp') as tmp, HTTPServer(('127.0.0.1', 0), Local) as upstream:
        endpoint = tmp + '/test.sock'
        policy = dict(count=2, applications=True, local_ports=[upstream.server_port], lan_ports=[], networks=[])
        target = dict(kind='local', port=upstream.server_port)
        if getattr(request, 'param', False):
            policy['endpoints'] = [target]
        origins = pool.slots('sample', policy)
        domains = [dict(domain='example.org', apex=True, subdomains=False)]
        files, config = publisher.render(tmp, {'demo': tmp + '/static.sock'}, domains, dict(
            automatic=policy, guard=dict(operation='route_change'), security=dict(token=True),
            scope='isolated-local-v1'), publisher='sample')
        assert all(r['socket'] in config and host._sha(host._json(r)) in config for r in origins.values())
        manifest = json.loads(files['provider.json'])
        assert manifest['check'] == host._sha(files['check'])
        assert len(publisher.selector_digests(manifest)) == 4
        for data, code in ((host._json(origins['auto-1']), 0), (b'{"port":8080}', 1)):
            assert subprocess.run([sys.executable, '-I', '-c', files['check'].decode()], input=data).returncode == code
        monkeypatch.setattr(listener, 'binding', lambda *args: target)
        with listener.Listener(endpoint, listener.Handler, client=None, bind_and_activate=False) as server:
            server.edge_uid = os.getuid()
            server.publisher, server.slot = 'sample', 'auto-1'
            server.runtime = Path(tmp) / 'runtime.sock'
            server.manifest = dict(automatic=policy, route_domains=domains)
            server.socket.bind(endpoint)
            server.server_activate()
            for item in (server, upstream):
                threading.Thread(target=item.serve_forever, daemon=True).start()

            def request(path='/', hostname='example.org', method='GET'):
                with socket.socket(socket.AF_UNIX) as conn:
                    conn.settimeout(4)
                    conn.connect(endpoint)
                    conn.sendall((f'{method} {path} HTTP/1.1\r\nHost: {hostname}\r\nCookie: secret=yes\r\n'
                                  'Authorization: private\r\nConnection: close\r\n\r\n').encode())
                    with http.client.HTTPResponse(conn) as reply:
                        reply.begin()
                        return reply.status, reply.headers, reply.read()
            try:
                yield request, visits, target
            finally:
                server.shutdown()
                upstream.shutdown()


@pytest.mark.parametrize('entry', [True], indirect=True)
def test_listener_rechecks_live_grant(entry, monkeypatch):
    request, visits, target = entry
    grants = []
    monkeypatch.setattr(listener.network, 'read', lambda *a, **kw: dict(enabled=grants))
    assert request()[0] == 503 and not visits
    grants.append(target)
    assert request()[2] == b'display'
    grants.clear()
    assert request()[0] == request(listener.HEALTH)[0] == 503 and len(visits) == 1
    assert request(listener.HEALTH)[2] != pool.unavailable('sample', 'auto-1')
    grants.append(target)
    def revoke_during_fetch(source):
        grants.clear()
        return 'text/plain', b'withheld'
    monkeypatch.setattr(listener, 'page', revoke_during_fetch)
    status, _, body = request()
    assert status == 503 and b'withheld' not in body and not grants
    grants.append(target)

    def revoke_and_fail(source):
        grants.clear()
        raise TimeoutError

    monkeypatch.setattr(listener, 'page', revoke_and_fail)
    status, _, body = request(listener.HEALTH)
    assert status == 503 and body != pool.unavailable('sample', 'auto-1') and not grants


def test_network_anonymous_no_forwarding_or_redirect(entry):
    request, visits, _ = entry
    assert request('/admin')[0] == 404 and request(hostname='other.org')[0] == 403
    assert request(method='POST')[0] == 404 and not visits
    status, headers, body = request()
    assert status == 200 and body == b'display' and 'sandbox' in headers['Content-Security-Policy']
    assert 'Location' not in headers and 'Set-Cookie' not in headers
    assert request(listener.HEALTH)[2] == pool.health('sample', 'auto-1')
    assert request(listener.HEALTH)[0] == 503
    assert len(visits) == 3 and all(p == '/' and 'Cookie' not in h and 'Authorization' not in h for p, h in visits)


def test_application_exact_path_and_identity(entry, monkeypatch):
    request, visits, target = entry
    target.clear()
    target.update(kind='application', module='org.demo.app', package=42, path='/form')
    calls = []

    def respond(self, **kw):
        calls.append((self.target, kw['path'], kw['guest']['origin']))
        return SimpleNamespace(status=200, body='form', content_type='text/html', headers={}, location=None)
    monkeypatch.setattr(listener.PublicWebRuntimeClient, 'request', respond)
    assert request('/')[1]['Location'] == '/form'
    assert request('/api')[0] == request('/form?url=evil')[0] == 404
    assert request('/form', method='POST')[0] == 403
    assert request('/form')[2] == b'form'
    assert request(listener.HEALTH)[0] == 200
    assert calls == [(('org.demo.app', 42), '/form', 'https://example.org')] * 2 and not visits
    monkeypatch.setattr(listener.PublicWebRuntimeClient, 'request', lambda *a, **kw: SimpleNamespace(status=503))
    status, _, body = request(listener.HEALTH)
    assert status == 503 and body == pool.unavailable('sample', 'auto-1')
