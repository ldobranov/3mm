"""Optional CAP27 peer backend. Never runs as part of the privileged helper.

The operator owns the dedicated HTTPS listener, its certificate and local HTTP
origin sockets. No request can specify a port, path, nginx text or command.
"""
import hashlib
import hmac
import http.client
import json
import logging
import os
from pathlib import Path
import re
import secrets

from components.system_runtime import destination_pool, managed_services as host
from components.system_runtime.destinations import endpoints
from deployment.component_store import _fsync

require = host._require


def profiles(sockets):
    """Render the exact bytes for <id>.conf, including the rollback-only profile."""
    require(1 <= len(sockets) <= 31 and 'absent' not in sockets)
    result = {'absent': host._json({'absent': True})}
    for key, path in sockets.items():
        require(host._matches(host.NAME, key) and host._matches(r'/(?:[A-Za-z0-9_-]+/)+[A-Za-z0-9_-]+\.sock', path)
                and len(path) <= 107)
        result[key] = host._json({'http_socket': path})
    require(len(set(result.values())) == len(result))
    return result


def nginx_locations(root, sockets, domains, origins=None):
    """For a dedicated TLS server block only. Generate once, never on a UI request."""
    require(host._domains(domains) and host._matches(r'/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+', str(root)))
    names = []
    for zone in domains:
        base = zone['domain'].replace('.', r'\.')
        if zone['apex']:
            names.append(base)
        if zone['subdomains']:
            names.append(r'(?!xn--)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.' + base)
    approved = '^(?:' + '|'.join(names) + ')$'
    lines = ['open_file_cache off;', 'if ($http_host = "") { return 421; }',
             'if ($request !~ "^[^ ]+ /") { return 421; }',
             'if ($ssl_server_name != $host) { return 421; }',
             f'if ($host !~ "{approved}") {{ return 421; }}',
             'location = /.3mm-route-denied { return 404; }', 'location / {']
    targets = []
    upstreams = [(data, 'unix:' + sockets[key] + ':') for key, data in profiles(sockets).items()
                 if key != 'absent']
    if origins is not None:
        upstreams.extend((host._json(origins[key]), target) for key, target in endpoints(origins).items())
    require(len(upstreams) <= 31 and len({target for _, target in upstreams}) == len(upstreams))
    for index, (data, upstream) in enumerate(upstreams, 1):
        code = 450 + index
        lines += [f'    error_page {code} = @route_{index};',
                  f'    if (-f {root}/hosts/$host/{host._sha(data)}) {{ return {code}; }}']
        targets.append(f"""location @route_{index} {{
    proxy_intercept_errors off;
    proxy_next_upstream off;
    proxy_set_header Host $host;
    proxy_set_header Forwarded "";
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Proxy "";
    proxy_ignore_headers X-Accel-Redirect;
    proxy_pass http://{upstream};
}}""")
    return '\n'.join(lines + ['    return 404;', '}'] + targets) + '\n'


def selector_digests(descriptor):
    """Same finite selector set for the checker and both authenticated peer transports."""
    origins = descriptor.get('origins', {})
    digests = sorted([*descriptor['profiles'].values(), *(host._sha(host._json(v)) for v in origins.values())])
    require(len(set(digests)) == len(digests) <= 32 and all(host._matches(host.HASH, d) for d in digests))
    return frozenset(digests)


def render(root, sockets, domains, provider, *, publisher=None):
    """Provision one new publisher from operator inputs, never from a web plan.

    Return catalog files and the separate listener fragment. Do not edit any
    installed provider or grant the client additional operations.
    """
    require(provider['guard']['operation'] == 'route_change' and provider['security']['token'] is True
            and provider['scope'] == 'isolated-local-v1'
            and not {'profiles', 'default', 'route_suffix', 'route_domains'} & provider.keys())
    if 'automatic' in provider:
        from components.system_runtime.destination_pool import slots
        reserved = slots(publisher, provider['automatic'])
        origins = provider.get('origins', {})
        require(not reserved.keys() & origins.keys())
        provider = dict(provider, origins={**origins, **reserved})
    fragment = nginx_locations(root, sockets, domains, provider.get('origins'))
    entries = profiles(sockets)
    descriptor = dict(provider, route_domains=domains, default='absent',
                      profiles={k: host._sha(v) for k, v in entries.items()})
    files = {k + '.conf': data for k, data in entries.items()}
    if 'automatic' in provider:
        # Generate the complete closed checker only for a new, explicit automatic
        # publisher. Do not silently override an existing operator's checker.
        pins = tuple(sorted(selector_digests(descriptor)))
        checker = ("#!/usr/bin/python3 -I\nimport hashlib, sys\n"
                   "digest = hashlib.sha256(sys.stdin.buffer.read(65537)).hexdigest()\n"
                   f"raise SystemExit(0 if digest in {pins!r} else 1)\n").encode()
        require('check' not in descriptor or descriptor['check'] == host._sha(checker))
        files['check'] = checker
        descriptor['check'] = host._sha(checker)
    files['provider.json'] = host._json(descriptor)
    return files, fragment


class Table:
    """Adapter-owned private store. Only the immutable selectors need edge read access."""

    def __init__(self, root, template, manifest):
        self.root = Path(root)
        self.template = template
        self.manifest = manifest
        self.profiles = dict(manifest['profiles'])
        if 'origins' in manifest:
            # Peers know immutable selectors, not admin-assigned aliases.
            for key in endpoints(manifest['origins']):
                self.profiles['origin:' + key] = host._sha(host._json(manifest['origins'][key]))
            require(len(self.profiles) <= 32 and len(set(self.profiles.values())) == len(self.profiles))
        self.absent = self.profiles['absent']
        require(manifest['default'] == 'absent' and (host._domains(manifest['route_domains'])
                or 'domain_registry' in manifest and isinstance(host._effective_domains(manifest), list))
                and host._matches(host.NAME, template) and manifest['guard']['operation'] == 'route_change'
                and all(host._matches(host.HASH, d) for d in self.profiles.values()))

    def address(self, packet):
        route = packet['route']
        require(packet['service'] == route['template'] == self.template
                and packet['target'] == self.manifest['guard']['target']
                and packet['version'] == self.manifest['version'] and packet['operation'] == 'route_change'
                and host._matches('[0-9a-f]{32}', packet['request_id'])
                and host._matches(host.ROUTE_LABEL, route['service'])
                and route['intent'] in ('route_publish', 'route_change', 'provider')
                and host._delegated(self.manifest, route['hostname']))
        return route['hostname']

    def state(self, address):
        path = self.root / 'hosts' / address
        try:
            target = os.readlink(path)
        except FileNotFoundError:
            return self.absent, host._sha(b'absent:' + address.encode())
        require(host._matches(r'\.\./versions/[a-f0-9]{64}', target))
        version = self.root / 'versions' / target.split('/')[-1]
        marker, = version.iterdir()
        require(marker.name in self.profiles.values() and marker.is_file() and not marker.is_symlink())
        return marker.name, version.name


class Adapter(Table):
    """Use behind the authenticated, serial CAP23 adapter socket only."""

    def __init__(self, root, template, manifest, credential_sha256):
        super().__init__(root, template, manifest)
        self.credential = credential_sha256

    def handle(self, packet, token):
        import fcntl
        require(hmac.compare_digest(self.credential, hashlib.sha256(token).hexdigest()))
        address = self.address(packet)
        with (self.root / 'writer.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self._dispatch(address, packet)

    def _dispatch(self, address, packet):
        method, route = packet['method'], packet['route']
        require(method in ('inspect', 'apply', 'restore'))
        log = self.root / 'history' / packet['request_id']
        state = self.state(address)
        outcome = 'original'
        if log.exists():
            record = json.loads(log.read_bytes())
            require(record['route'] == route)
            outcome = 'unknown'
            for phase in ('original', 'changed', 'restored'):
                if tuple(record[phase]) == state:
                    outcome = phase
        if method != 'inspect':
            desired = packet['desired']
            require(route['intent'] != 'provider' and packet['expected'] == state[1]
                    and desired in self.profiles.values() and desired != state[0])
            if method == 'apply':
                require(not log.exists())
                if route['intent'] == 'route_publish':
                    require(state[0] == self.absent and desired != self.absent)
                elif self.absent in (state[0], desired):
                    require(host.lifecycle(self.manifest)
                            and state[1] != host._sha(b'absent:' + address.encode()))
                record = dict(route=route, original=state, changed=(desired, secrets.token_hex(32)),
                              restored=(state[0], secrets.token_hex(32)))
                with log.open('xb') as f:
                    f.write(host._json(record))
                    f.flush()
                    os.fsync(f.fileno())
                _fsync(log.parent)
                outcome = 'changed'
            else:
                require(outcome == 'changed' and record['original'] == [desired, packet['original']])
                outcome = 'restored'
            revision = record[outcome][1]
            version = self.root / 'versions' / revision
            version.mkdir()
            (version / desired).touch(exist_ok=False)
            _fsync(version)
            _fsync(version.parent)
            pointer = self.root / 'hosts' / address
            staged = pointer.with_name('.' + revision)
            staged.symlink_to('../versions/' + revision)
            require(self.state(address) == state)
            staged.replace(pointer)
            _fsync(pointer.parent)
            state = self.state(address)
            require(state == (desired, revision))
        return dict(digest=state[0], revision=state[1], outcome=outcome, ready=True)


class Observer(Table):
    """Separate UID. Both callbacks are operator-owned fresh verified HTTPS probes.

    fetch(address, path) returns (status, body) through the independent ingress.
    management() checks a separate known administration endpoint.
    """

    def __init__(self, root, template, manifest, fetch, management, fingerprints):
        super().__init__(root, template, manifest)
        self.fetch = fetch
        self.management = management
        fingerprints = dict(fingerprints)
        self.unavailable = {}
        for key, row in manifest.get('origins', {}).items():
            fingerprints['origin:' + key] = row['health']
            if row['kind'] == 'slot':
                self.unavailable[self.profiles['origin:' + key]] = destination_pool.unavailable(template, key)
        require(set(fingerprints) == set(self.profiles) - {'absent'}
                and len(set(fingerprints.values())) == len(fingerprints)
                and all(host._matches(host.HASH, value) for value in fingerprints.values()))
        self.fingerprints = {self.profiles[k]: v for k, v in fingerprints.items()}

    def handle(self, packet):
        address = self.address(packet)
        digest, revision = self.state(address)
        require(packet['method'] == 'probe' and (digest, revision) == (packet['digest'], packet['revision']))
        # Correlate with the helper's recovery log. Never log the response,
        # address, cookies, or arbitrary exception messages.
        log = logging.getLogger(__name__)
        try:
            status, body = self.fetch(address, '/.well-known/route-health')
        except (OSError, http.client.HTTPException) as exc:
            log.warning('Route health request=%s failure=%s', packet['request_id'], type(exc).__name__)
            raise ValueError('route health unavailable') from None
        offline = status == 503 and digest in self.unavailable and body == self.unavailable[digest]
        if digest == self.absent:
            require(status == 404)
            if host.lifecycle(self.manifest):
                require(self.fetch(address, '/')[0] == 404)
        elif not offline:
            if status != 200 or host._sha(body) != self.fingerprints[digest]:
                log.warning('Route health request=%s status=%d failure=%s', packet['request_id'],
                            status, 'status' if status != 200 else 'fingerprint')
                raise ValueError('route health rejected')
        require(self.fetch(address, '/.3mm-route-denied')[0] == 404 and self.management() is True)
        require(self.state(address) == (digest, revision))
        proof = dict(digest=digest, revision=revision, independent=True, management=True,
                     allowed=not offline, denied=True, tls=True)
        if offline:
            proof['unavailable'] = True
        return proof
