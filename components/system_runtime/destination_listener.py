"""Unprivileged CAP30 data plane. One pre-bound Unix socket per immutable slot."""
import argparse
from contextlib import ExitStack
import copy
import http.client
import json
import os
from pathlib import Path
import socket
import stat
import struct
import threading

from components.public_web.server import (
    GuestPage, PublicWebHTTPServer, PublicWebRequestHandler, PublicWebRuntimeClient, PublicWebRuntimeError,
)
from components.system_runtime import destination_pool as pool, managed_services as host
from components.system_runtime import destination_policy as network

HEALTH = '/.well-known/route-health'
LIMIT = 1024 * 1024


def binding(name, slot, policy):
    path = host.STATE / '.destinations' / name / 'bindings.json'
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        st = os.fstat(f.fileno())
        host._require(stat.S_ISREG(st.st_mode) and not st.st_uid and not st.st_mode & 0o022
                      and st.st_nlink == 1 and 0 < st.st_size <= 65536)
        rows = json.loads(f.read(65537))
    row, = (r for r in rows.values() if r['origin'] == slot)
    host._require('retired' not in row)
    host._require(row['digest'] == host._sha(host._json(pool.slots(name, policy)[slot])))
    if row['source']['kind'] == 'application':
        pool.check(policy, row['source'])
    return row['source']


def page(source):
    """Fixed anonymous request. No client headers, redirects, cookies or proxy environment."""
    ip = source.get('ip', '127.0.0.1')
    conn = http.client.HTTPConnection(ip, source['port'], timeout=3)
    try:
        conn.request('GET', '/', headers={'Connection': 'close'})
        with conn.getresponse() as response:
            mime = response.headers.get_content_type()
            host._require(response.status == 200 and 'Content-Encoding' not in response.headers
                          and mime in ('text/html', 'text/plain', 'application/json', 'image/png', 'image/jpeg'))
            data = response.read(LIMIT + 1)
            host._require(0 < len(data) <= LIMIT and response.length in (0, None))
            return mime, data
    finally:
        conn.close()


class Handler(PublicWebRequestHandler):
    def reply(self, status, data=b'', mime='text/plain', location=None):
        self.send_response(status)
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "sandbox; default-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Connection', 'close')
        if location:
            self.send_header('Location', location)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def serve(self):
        self.close_connection = True
        server = self.server
        hostname = self.headers.get('Host')
        if (self.headers.get_all('Host') != [hostname] or not host._delegated(server.manifest, hostname)
                or self.path != self.requestline.split()[1]):
            return self.reply(403)
        if self.path == '/.3mm-route-denied' or self.path.startswith('/__3mm_component__'):
            return self.reply(404)
        target = binding(server.publisher, server.slot, server.manifest['automatic'])
        if target['kind'] != 'application':
            if self.command != 'GET' or self.path not in ('/', HEALTH):
                return self.reply(404)
            policy = server.manifest['automatic']
            before = network.check(server.publisher, policy, target, listener=True)
            try:
                mime, data = page(target)
            except (OSError, ValueError, http.client.HTTPException):
                if self.path != HEALTH:
                    raise
                host._require(network.check(server.publisher, policy, target, listener=True) == before)
                return self.reply(503, pool.unavailable(server.publisher, server.slot))
            host._require(network.check(server.publisher, policy, target, listener=True) == before)
            if self.path == '/':
                return self.reply(200, data, mime)
        else:
            path = target['path']
            # Sharing a mutable form origin or application client across hosts is unsafe.
            scoped = copy.copy(server)
            scoped.admit_form = server.admit_form
            scoped.form_origin = 'https://' + hostname
            scoped.form_host = hostname
            scoped.guest_forms = True
            scoped.client = PublicWebRuntimeClient(server.runtime, timeout_seconds=10,
                                                   target=(target['module'], target['package']))
            self.server = scoped
            if self.command == 'POST':
                return super().do_POST() if self.path == path else self.reply(404)
            if self.path == path:
                return super().do_GET()
            if self.path == '/':
                return self.reply(302, location=path)
            if self.path != HEALTH:
                return self.reply(404)
            try:
                result = scoped.client.request(method='GET', path=path, query={}, headers={'accept': 'text/html'},
                                               guest={'origin': scoped.form_origin, 'cookie': None})
                response = result.response if isinstance(result, GuestPage) else result
                host._require(response.status == 200 and self._body(response))
            except (OSError, ValueError, PublicWebRuntimeError):
                return self.reply(503, pool.unavailable(server.publisher, server.slot))
        self.reply(200, pool.health(server.publisher, server.slot))

    def do_GET(self):
        try:
            self.serve()
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, PublicWebRuntimeError):
            self._write_error(503)

    do_POST = do_GET


class Listener(PublicWebHTTPServer):
    address_family = socket.AF_UNIX

    def get_request(self):
        conn, _ = self.socket.accept()
        if struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] != self.edge_uid:
            conn.close()
            raise OSError('edge required')
        return conn, ('edge', 0)

    def handle_error(self, request, client_address):
        pass  # Never log guest data.


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('publisher')
    parser.add_argument('--edge-uid', type=int)
    args = parser.parse_args()
    name = args.publisher
    if args.edge_uid is None:
        import pwd
        from components.system_runtime.publisher_setup import NAME
        host._require(name == NAME)
        args.edge_uid = pwd.getpwnam('route3mm-edge').pw_uid
    host._require(os.geteuid() != 0 and args.edge_uid > 0 and host._matches(host.NAME, name))
    manifest = json.loads((host.source_path(name) / 'provider.json').read_bytes())
    with ExitStack() as stack:
        for slot, row in pool.slots(name, manifest['automatic']).items():
            host._require(manifest['origins'][slot] == row)
            path = Path(row['socket'])
            server = stack.enter_context(Listener(str(path), Handler, client=None, bind_and_activate=False))
            server.publisher, server.slot, server.manifest = name, slot, manifest
            server.runtime = Path('/run/3mm-public-web/runtime.sock')
            server.edge_uid = args.edge_uid
            server.socket.bind(str(path))
            path.chmod(0o660)
            server.server_activate()
            threading.Thread(target=server.serve_forever, daemon=True).start()
        threading.Event().wait()


if __name__ == '__main__':
    main()
