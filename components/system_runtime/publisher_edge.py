"""One dedicated local TLS origin; never bind the management or public listener."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl

from components.system_runtime import publisher_setup as setup, route_publisher as rp
from components.system_runtime import managed_services as host

ADDRESS = ('127.0.0.1', 19443)
LIMIT = 1024 * 1024


def fetch(address, path):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(host.STATE / setup.NAME / 'edge.pem'))
    with socket.create_connection(ADDRESS, timeout=.5) as conn:
        with context.wrap_socket(conn, server_hostname=address) as tls:
            tls.sendall(f'GET {path} HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\n\r\n'.encode('ascii'))
            if path == '/.well-known/route-health':
                tls.settimeout(host.ROUTE_HEALTH_SECONDS)
            with http.client.HTTPResponse(tls) as response:
                response.begin()
                return response.status, response.read(8192)


class Edge(ThreadingHTTPServer):
    def get_request(self):
        raw, address = super().get_request()
        raw.settimeout(5)
        return self.context.wrap_socket(raw, server_side=True, do_handshake_on_connect=False), address

    def handle_error(self, request, client_address):
        pass  # Never log guest input.


class Request(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, status, data=b''):
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve(self):
        server = self.server
        name = server.hostname
        if (self.headers.get_all('Host') not in ([name], [name + ':19443'])
                or self.requestline.split()[1] != self.path or not self.path.startswith('/')
                or 'Transfer-Encoding' in self.headers or 'Expect' in self.headers):
            return self.respond(400)
        if self.path == '/.3mm-route-denied':
            return self.respond(404)
        digest, _ = server.table.state(name)
        if digest == server.table.absent:
            return self.respond(404)
        if digest == server.table.profiles['welcome']:
            if self.command == 'GET' and self.path in ('/', '/.well-known/route-health'):
                return self.respond(200, setup.WELCOME)
            return self.respond(404)
        # Reconstruct a single bounded request, never forward hop-by-hop fields.
        length = self.headers.get('Content-Length', '0')
        if not (length.isascii() and length.isdecimal() and len(length) <= 7
                and int(length) <= LIMIT and len(self.headers.get_all('Content-Length', [])) <= 1):
            return self.respond(400)
        headers = {'Host': name, 'Connection': 'close', 'X-Forwarded-Proto': 'https'}
        for key in ('Accept', 'Content-Type', 'Cookie', 'Origin', 'Sec-Fetch-Site'):
            if key in self.headers:
                if len(self.headers.get_all(key)) != 1 or any(ord(c) < 32 for c in self.headers[key]):
                    return self.respond(400)
                headers[key] = self.headers[key]
        body = self.rfile.read(int(length))
        if len(body) != int(length):
            return self.respond(400)
        with socket.socket(socket.AF_UNIX) as upstream:
            upstream.settimeout(12)
            upstream.connect(server.slots[digest])
            conn = http.client.HTTPConnection(name)
            conn.sock = upstream
            conn.request(self.command, self.path, body, headers)
            with conn.getresponse() as result:
                data = result.read(LIMIT + 1)
                host._require(len(data) <= LIMIT)
                self.send_response(result.status)
                for key, value in result.getheaders():
                    if key.lower() not in ('server', 'date', 'connection', 'content-length', 'transfer-encoding'):
                        self.send_header(key, value)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

    def do_GET(self):
        try:
            self.serve()
        except (ValueError, KeyError, OSError, http.client.HTTPException):
            self.respond(503)

    do_POST = do_GET


def create_server():
    src = host.STATE / setup.NAME
    manifest = json.loads((src / 'provider.json').read_bytes())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(src / 'edge.pem', Path(os.environ['CREDENTIALS_DIRECTORY']) / 'edge.key')
    server = Edge(ADDRESS, Request)
    server.hostname = manifest['route_domains'][0]['domain']
    context.sni_callback = lambda s, name, ctx: None if name == server.hostname else ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
    server.context = context
    server.table = rp.Table(setup.TABLE, setup.NAME, manifest)
    server.slots = {host._sha(host._json(v)): v['socket'] for v in manifest['origins'].values()}
    return server


if __name__ == '__main__':
    with create_server() as server:
        server.serve_forever()
