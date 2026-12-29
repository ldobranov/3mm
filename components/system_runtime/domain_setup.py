"""CAP28. Optional unprivileged domain broker. Never run in Core or the root helper."""
import base64
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import struct
import subprocess
import time
from urllib.parse import urlencode

from components.system_runtime.managed_services import valid_domain, _require as require
from deployment.component_store import _write, _fsync

ID = r'[0-9a-f]{32}'
TUNNEL = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'


def save(path, data, mode=0o600):
    _write(path, json.dumps(data, sort_keys=True).encode(), mode=mode)


def fetch_public(name, path):
    """Use a fresh globally routable address, no redirects or environment proxy."""
    require(valid_domain(name))
    candidates = socket.getaddrinfo(name, 443, socket.AF_INET, socket.SOCK_STREAM)
    ip = candidates[0][4][0]
    require(ipaddress.ip_address(ip).is_global and not ipaddress.ip_address(ip).is_multicast)
    with socket.create_connection((ip, 443), timeout=1.6) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=name) as sock:
            sock.sendall(f'GET {path} HTTP/1.1\r\nHost: {name}\r\nConnection: close\r\nCache-Control: no-cache\r\n\r\n'.encode())
            with http.client.HTTPResponse(sock) as response:
                response.begin()
                return response.status, response.read(1024)


class Cloudflare:
    """One zone-scoped token per plan. No zone setting or existing record updates."""

    def __init__(self, token):
        require(re.fullmatch(r'[A-Za-z0-9._-]{20,250}', token))
        self.token = token

    def call(self, method, path, body=None):
        conn = http.client.HTTPSConnection('api.cloudflare.com', timeout=4)
        try:
            conn.request(method, '/client/v4/' + path, json.dumps(body) if body else None, {
                'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'})
            response = conn.getresponse()
            require(200 <= response.status < 300)
            data = json.loads(response.read(524289))
            require(data['success'] is True)
            return data['result']
        finally:
            conn.close()

    def check(self, zone, name):
        require(valid_domain(zone) and valid_domain(name) and (name == zone or name.partition('.')[2] == zone))
        item, = self.call('GET', 'zones?' + urlencode(dict(name=zone)))
        require(item['name'] == zone and item['status'] == 'active' and item['type'] == 'full')
        z, account = item['id'], item['account']['id']
        require(re.fullmatch(ID, z) and re.fullmatch(ID, account))
        for hostname in (name, '*.' + zone):
            require(self.call('GET', f'zones/{z}/dns_records?' + urlencode(dict(name=hostname))) == [])
        packs = self.call('GET', f'zones/{z}/ssl/certificate_packs')
        require(any(p['status'] == 'active' and any(h == name or h == '*.' + zone and name != zone
                    for h in p['hosts']) for p in packs))
        return dict(zone_id=z, account=account)

    def tunnel(self, account, label, secret):
        item = self.call('POST', f'accounts/{account}/cfd_tunnel',
                         dict(name=label, config_src='local', tunnel_secret=secret))
        require(item['name'] == label and re.fullmatch(TUNNEL, item['id'])
                and item.get('remote_config') is not True)
        return item['id']

    def dns(self, z, name, tunnel, plan):
        spec = dict(type='CNAME', name=name, content=tunnel + '.cfargotunnel.com',
                    proxied=True, ttl=1, comment='3mm-' + plan[:24])
        obj = self.call('POST', f'zones/{z}/dns_records', spec)
        require(re.fullmatch(ID, obj['id']) and all(obj[k] == v for k, v in spec.items()))
        return dict(id=obj['id'], **spec)

    def undo_dns(self, z, expected):
        path = f"zones/{z}/dns_records/{expected['id']}"
        obj = self.call('GET', path)
        require(all(obj[k] == v for k, v in expected.items()))
        require(self.call('DELETE', path)['id'] == expected['id'])

    def undo_tunnel(self, account, tunnel, label):
        path = f'accounts/{account}/cfd_tunnel/{tunnel}'
        obj = self.call('GET', path)
        require(obj['id'] == tunnel and obj['name'] == label and not obj.get('connections'))
        self.call('DELETE', path)


class Connector:
    """One dedicated locally managed connector. It cannot reach the administration UI by config."""

    def __init__(self, base, port):
        self.base = base
        self.port = port
        self.process = None
        self.credentials = base / 'connector.json'
        self.config = base / 'connector.yml'

    def current(self):
        if self.credentials.exists():
            return json.loads(self.credentials.read_bytes())
        return None

    def prepare(self, account, tunnel, secret):
        require(not self.current() and re.fullmatch(TUNNEL, tunnel))
        save(self.credentials, dict(AccountTag=account, TunnelID=tunnel, TunnelSecret=secret))
        # JSON is a YAML subset. Never accept ingress URLs, paths or additional arguments from a caller.
        save(self.config, {'tunnel': tunnel, 'credentials-file': str(self.credentials),
                           'ingress': [{'service': f'http://127.0.0.1:{self.port}'}]})
        self.start()

    def start(self):
        if self.current() and (self.process is None or self.process.poll() is not None):
            self.process = subprocess.Popen(['/usr/bin/cloudflared', 'tunnel', '--no-autoupdate',
                                             '--config', str(self.config), 'run'],
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, env={'HOME': str(self.base)})

    def discard(self, tunnel):
        require(self.current()['TunnelID'] == tunnel)
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=8)
        self.credentials.unlink()
        self.config.unlink(missing_ok=True)
        _fsync(self.base)


class Broker:
    def __init__(self, root, connector, blocked, client=Cloudflare, fetch=fetch_public):
        self.root, self.connector, self.blocked = root, connector, blocked
        self.client, self.fetch = client, fetch
        self.active = root / 'active.json'
        self.journal = root / 'private' / 'transaction.json'
        self.job = self.api = None
        self.state = 'review' if self.journal.exists() else 'idle'
        self.limit = 0

    def names(self):
        return json.loads(self.active.read_bytes())

    def status(self, binding):
        out = dict(status=self.state, domains=self.names(), provider='Cloudflare')
        if self.job:
            if self.job['binding'] != binding:
                return dict(out, status='busy')
            out.update({k: self.job[k] for k in ('plan', 'zone', 'hostname', 'new_connector', 'deadline')})
        return out

    def finish(self, status):
        self.job = self.api = None
        self.state = status

    def preview(self, body):
        name, zone = body['hostname'], body['zone']
        require(not self.job and not self.journal.exists() and name not in self.blocked
                and name not in self.names() and len(self.names()) < 16)
        api = self.client(body['token'])
        origin = api.check(zone, name)
        current = self.connector.current()
        require(not current or origin['account'] == current['AccountTag'])
        self.limit = time.monotonic() + 120
        self.job = dict(binding=body['binding'], zone=zone, hostname=name, origin=origin,
                        plan=secrets.token_hex(32), new_connector=not current,
                        existing=current['TunnelID'] if current else None, deadline=int(time.time()) + 120)
        self.api = api
        self.state = 'preview'

    def apply(self):
        job = self.job
        name, origin = job['hostname'], job['origin']
        require(self.api.check(job['zone'], name) == origin and time.monotonic() < self.limit)
        current = self.connector.current()
        require((current['TunnelID'] if current else None) == job['existing'])
        self.state = 'checking'
        self.limit = time.monotonic() + 90
        job['deadline'] = int(time.time()) + 90
        job['label'] = '3mm-' + job['plan'][:24]
        job['uncertain'] = True
        save(self.journal, job)
        try:
            if job['new_connector']:
                secret = base64.b64encode(secrets.token_bytes(32)).decode()
                job['tunnel'] = self.api.tunnel(origin['account'], job['label'], secret)
                job['uncertain'] = False
                save(self.journal, job)
                self.connector.prepare(origin['account'], job['tunnel'], secret)
            else:
                job['tunnel'] = current['TunnelID']
            job['uncertain'] = True
            save(self.journal, job)
            job['dns'] = self.api.dns(origin['zone_id'], name, job['tunnel'], job['plan'])
            job['uncertain'] = False
            save(self.journal, job)
        except Exception:
            self.rollback()

    def rollback(self):
        job = self.job
        try:
            require(not job['uncertain'])
            if 'dns' in job:
                self.api.undo_dns(job['origin']['zone_id'], job['dns'])
            if job['new_connector']:
                if self.connector.current():
                    self.connector.discard(job['tunnel'])
                self.api.undo_tunnel(job['origin']['account'], job['tunnel'], job['label'])
            self.journal.unlink()
            self.finish('restored')
        except Exception:
            self.finish('review')

    def proof(self):
        status, body = self.fetch(self.job['hostname'], '/.well-known/3mm-entry?' + secrets.token_hex(12))
        require(status == 200 and body == (self.root / 'proof').read_bytes())

    def tick(self):
        if self.job and time.monotonic() >= self.limit:
            if self.state == 'preview':
                self.finish('expired')
            else:
                self.rollback()
        if self.state == 'checking':
            try:
                self.proof()
                self.state = 'ready'
            except (ValueError, OSError, http.client.HTTPException):
                pass

    def handle(self, body):
        step, binding = body['step'], body['binding']
        require(re.fullmatch('[a-f0-9]{64}', binding))
        if step == 'preview':
            self.preview(body)
        elif step != 'status':
            require(self.job and self.job['binding'] == binding and self.job['plan'] == body['plan']
                    and body['approved'] is True and time.monotonic() < self.limit)
            if step == 'apply' and self.state == 'preview':
                self.apply()
            elif step == 'confirm' and self.state == 'ready':
                self.proof()
                require(time.monotonic() < self.limit)
                save(self.active, self.names() + [self.job['hostname']], 0o644)
                self.finish('applied')
                self.journal.unlink()
            else:
                raise ValueError()
        return self.status(binding)


def serve(root, port, blocked, uid):
    """Single-writer systemd service. Only the pinned Core user can reach it."""
    require(os.geteuid() > 0 and root.name == str(os.geteuid()) and uid != os.geteuid())
    connector = Connector(root / 'private', port)
    broker = Broker(root, connector, blocked)
    path = Path('/run/3mm-domain-setup/control')
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(str(path))
        path.chmod(0o660)
        listener.listen(4)
        listener.settimeout(1)
        next_start = 0
        while True:
            if time.monotonic() >= next_start:
                next_start = time.monotonic() + 10
                connector.start()
            broker.tick()
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            with conn:
                conn.settimeout(2)
                if struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] != uid:
                    continue
                try:
                    raw = conn.recv(4097)
                    require(0 < len(raw) <= 4096)
                    value = broker.handle(json.loads(raw))
                except Exception:
                    value = dict(status='refused')
                finally:
                    raw = None
                try:
                    conn.sendall(json.dumps(value).encode())
                except OSError:
                    pass
