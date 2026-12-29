"""Exercise the actual private admin entry, without a system nginx service."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import socket
import subprocess
from threading import Thread
import time

import pytest

from components.admin_web.unified import render
from components.admin_web.tests.test_server import _server


@pytest.mark.parametrize("name", ["relative.sock", "/run/../bad.sock", "/run/a;include x.sock", "/run/$host.sock"])
def test_private_socket_only(name):
    with pytest.raises(ValueError):
        render(name)


class _API(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith('/api/denied'):
            self.send_error(403)
            return
        if self.path.startswith('/api/missing'):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps([self.command, self.path, self.headers.get("Upgrade"),
                                     self.headers.get("Authorization")]).encode())

    do_POST = do_GET


@pytest.mark.skipif(not shutil.which("nginx") or not hasattr(socket, "AF_UNIX"), reason="requires local nginx and Unix sockets")
def test_admin_root(tmp_path: Path):
    endpoint = tmp_path / "admin.sock"
    (tmp_path / "index.html").write_bytes(b"<html>panel</html>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_bytes(b"app()")
    with ThreadingHTTPServer(("127.0.0.1", 0), _API) as api, _server(tmp_path) as web:
        thread = Thread(target=api.serve_forever, daemon=True)
        thread.start()
        config = tmp_path / "http.conf"
        config.write_text(
            "daemon off; master_process off; pid test.pid; error_log stderr; events {} "
            "http { access_log off; client_body_temp_path body; proxy_temp_path proxy; "
            "fastcgi_temp_path fastcgi; uwsgi_temp_path uwsgi; scgi_temp_path scgi; "
            + render(str(endpoint), web_port=int(web.rsplit(':', 1)[1]), core_port=api.server_port)
            + "}", encoding='ascii')

        def request(path, method="GET", expected=200, **headers):
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(3)
                sock.connect(str(endpoint))
                conn = http.client.HTTPConnection("panel.local")
                conn.sock = sock
                conn.request(method, path, headers={"Connection": "close", **headers})
                with conn.getresponse() as res:
                    assert res.status == expected
                    return res.read()

        try:
            with subprocess.Popen(["nginx", "-e", "stderr", "-p", str(tmp_path) + "/", "-c", str(config)]) as proc:
                try:
                    deadline = time.monotonic() + 4
                    while not endpoint.exists() and time.monotonic() < deadline:
                        assert proc.poll() is None
                        time.sleep(.025)
                    assert request("/") == request("/settings", Accept="text/html") == b"<html>panel</html>"
                    assert request("/custom/path", **{"Sec-Fetch-Mode": "navigate"}) == b"<html>panel</html>"
                    assert request("/assets/app.js") == b"app()"
                    assert json.loads(request("/runtime-config.json")) == {"backend_url": ""}
                    for path in ("/menu/read/bg", "/settings", "/settings/read", "/future/data?a=1&b=2"):
                        assert json.loads(request(path, Authorization="Bearer fixture")) == [
                            "GET", path, None, "Bearer fixture"]
                    assert json.loads(request("/future", "POST", Accept="text/html"))[0] == "POST"
                    assert json.loads(request("/channel", Upgrade="websocket"))[2] == "websocket"
                    request("/api/denied", expected=403, Accept="text/html")
                    request("/api/missing", expected=404, Accept="text/html")
                    request("/runtime-config.json", "POST", 405)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
        finally:
            api.shutdown()
            thread.join(timeout=2)
