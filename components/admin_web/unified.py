"""Render the opt-in Core admin HTTP entry for a trusted local reverse proxy.

A private socket in the proxy's 0700 runtime directory keeps this entry off
public listeners. Only the outer listener decides who may use it and supplies
sanitized forwarding headers. Core authentication is still mandatory.
"""
from __future__ import annotations

import argparse
import re


def render(socket_path: str, *, web_port: int = 8080, core_port: int = 8887) -> str:
    """Return one nginx http-context fragment, without any site or app names."""
    if (not re.fullmatch(r"/(?:[a-zA-Z0-9_-]+/)+[a-zA-Z0-9_-]+\.sock", socket_path)
            or len(socket_path) > 107):
        raise ValueError("Invalid private HTTP socket path")
    if web_port == core_port or any(type(p) is not int or not 1 <= p <= 65535 for p in (web_port, core_port)):
        raise ValueError("Expected distinct local HTTP ports")
    # Default to Core, including new endpoints, arbitrary verbs and upgrades.
    # A browser document navigation and an API read can share a URL. Never
    # retry after a backend error or turn a failed API call into HTML.
    return r"""
map $http_upgrade $mm_upgrade {
    default "";
    ~*^websocket$ websocket;
}
map $mm_upgrade $mm_connection {
    default close;
    websocket upgrade;
}
map "$request_method:$http_sec_fetch_mode:$http_accept" $mm_document {
    default 127.0.0.1:@CORE@;
    ~^(GET|HEAD):navigate: 127.0.0.1:@WEB@;
    ~*^(GET|HEAD)::.*text/html 127.0.0.1:@WEB@;
}
map $uri $mm_read {
    default $mm_document;
    ~^/api(/|$) 127.0.0.1:@CORE@;
    / 127.0.0.1:@WEB@;
    /index.html 127.0.0.1:@WEB@;
    /favicon.ico 127.0.0.1:@WEB@;
    ~^/(assets|compiled-ui|licenses|uploads)(/|$) 127.0.0.1:@WEB@;
}
map "$request_method:$mm_upgrade" $mm_target {
    default 127.0.0.1:@CORE@;
    ~^(GET|HEAD):$ $mm_read;
}
server {
    listen unix:@SOCKET@;
    server_name _;
    location = /runtime-config.json {
        if ($request_method !~ ^(GET|HEAD)$) { return 405; }
        default_type application/json;
        add_header Cache-Control no-store;
        return 200 '{"backend_url":""}';
    }
    location / {
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header Connection $mm_connection;
        proxy_set_header Upgrade $mm_upgrade;
        proxy_set_header Forwarded "";
        proxy_set_header Proxy "";
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 300;
        proxy_connect_timeout 3;
        proxy_redirect off;
        add_header Vary "Accept, Sec-Fetch-Mode";
        proxy_pass http://$mm_target;
    }
}
""".replace("@CORE@", str(core_port)).replace("@WEB@", str(web_port)).replace("@SOCKET@", socket_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("socket_path")
    print(render(parser.parse_args().socket_path))
