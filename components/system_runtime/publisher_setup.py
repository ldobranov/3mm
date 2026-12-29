"""One opt-in, local-only publisher. Installer-owned identities, never supplied by a client."""
import os
from pathlib import Path
import secrets
import tempfile
import time
from ipaddress import IPv4Network

from components.system_runtime import managed_services as host, destination_pool as pool
from deployment.component_store import _write, _fsync

NAME = 'device-routes'
ROLES = ('adapter', 'observer', 'edge')
UNITS = (host._unit(NAME), '3mm-route-observer.service', '3mm-route-edge.service',
         '3mm-route-listener.service')
TABLE = Path('/var/lib/3mm-routes') / NAME
WELCOME = b'Local route ready'
require = host._require


def accounts():
    import pwd
    import grp
    import subprocess
    users = ['route3mm-' + role for role in ROLES]
    if set(users) & ({u.pw_name for u in pwd.getpwall()} | {g.gr_name for g in grp.getgrall()}):
        raise ValueError('Publisher accounts already exist')
    for user in users:
        subprocess.run(['/usr/sbin/useradd', '--system', '--no-create-home', '--user-group',
                        '--shell', '/usr/sbin/nologin', user], check=True)
    return identities(), grp.getgrnam(users[-1]).gr_gid, grp.getgrnam('3mm-public').gr_gid


def identities():
    import pwd
    return {r: pwd.getpwnam('route3mm-' + r).pw_uid for r in ROLES}


def provision():
    """Full installer only. No publishers, grants, routes or network listeners on install."""
    for folder in (host.CATALOG, host.STATE, TABLE.parent):
        folder.mkdir(exist_ok=True, mode=0o755)
        host._trusted(folder, True)
    marker = host.CATALOG / NAME
    if os.path.lexists(marker):
        # Even an unrelated provider with this name is never adopted.
        return
    if any(host.CATALOG.iterdir()) or any(host.STATE.iterdir()) or os.path.lexists(TABLE):
        return
    ids, edge_group, public_group = accounts()
    for directory in (TABLE, TABLE / 'versions', TABLE / 'hosts', TABLE / 'history'):
        directory.mkdir(mode=0o700)
        os.chown(directory, ids['adapter'], edge_group)
        directory.chmod(0o700 if directory.name == 'history' else 0o750)
    bank = host.STATE / '.destinations' / NAME
    bank.parent.mkdir(mode=0o755)
    bank.mkdir(mode=0o750)
    os.chown(bank, os.geteuid(), public_group)
    _write(bank / 'bindings.json', b'{}', mode=0o644)
    journal = host.STATE / '.journal'
    journal.mkdir(mode=0o700)
    _write(journal / '.created-routes', b'{}')
    marker.mkdir(mode=0o755)
    _write(marker / '.bootstrap', host._json(ids), mode=0o644)


def validate(data):
    require(data['service'] == NAME and data['operation'] == 'route_publish'
            and host.valid_domain(data['hostname']) and data['hostname'] != 'admin.localhost'
            and type(data['endpoints']) is list and len(data['endpoints']) <= 16)
    for i, row in enumerate(data['endpoints']):
        require(pool.source(row)['kind'] in ('lan', 'local') and row not in data['endpoints'][:i])
        if row['kind'] == 'local':
            require(row['port'] != 19443)


def specification(data, ids, pins):
    validate(data)
    spec = dict(name=NAME, module=data['module_id'], target='device-edge', version='1.0.0',
                socket_group='route3mm-edge', slots=12, pins=pins, lifecycle=True,
                management_host='admin.localhost',
                domains=[dict(domain=data['hostname'], apex=True, subdomains=False)],
                profiles={'welcome': dict(socket='/run/3mm-route-edge/welcome.sock',
                                          health=host._sha(WELCOME))},
                **{role + '_uid': ids[role] for role in ROLES})
    if data['endpoints']:
        networks = {str(IPv4Network(row['ip'] + '/24', strict=False))
                    for row in data['endpoints'] if row['kind'] == 'lan'}
        spec['network_access'] = dict(networks=sorted(networks), endpoints=data['endpoints'])
    return spec


def materialize(data, spec, files, manifest):
    """The immutable directory rename is the activation point. Never repair a lost ledger."""
    from components.system_runtime import destination_policy as policy, managed_security as vault
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from datetime import datetime, timedelta, timezone

    hostname = data['hostname']
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, NAME)])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
            .sign(key, hashes.SHA256()))
    token = secrets.token_hex(32).encode()
    pem = serialization.Encoding.PEM
    dest = host.STATE / NAME
    require(not os.path.lexists(dest) and pool.bindings(NAME) == {})
    with tempfile.TemporaryDirectory(dir=host.STATE) as scratch:
        tmp = Path(scratch) / NAME
        tmp.mkdir(mode=0o755)
        for k, blob in files.items():
            _write(tmp / k.removeprefix('catalog/'), blob, mode=0o755 if k == 'catalog/check' else 0o644)
        _write(tmp / 'program', PROGRAM.read_bytes(), mode=0o644)
        _write(tmp / 'current.conf', files['catalog/absent.conf'], mode=0o644)
        _write(tmp / 'owner', host._json([NAME, manifest['binary'], manifest['unit'], manifest['version']]))
        _write(tmp / 'edge.pem', cert.public_bytes(pem), mode=0o644)
        _write(tmp / 'edge.key', key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        _write(tmp / 'credential.sha', host._sha(token).encode(), mode=0o644)
        sec = tmp / '.security'
        sec.mkdir(mode=0o700)
        _write(sec / 'seal.key', vault.Fernet.generate_key())
        _write(sec / 'tokens.json', host._json(dict(active=vault._seal(sec, 'active', token), pending=None)))
        require(vault._tokens(sec)['active'] and host._sha(host._read(tmp / 'program')) == manifest['binary'])
        if 'network_access' in spec:
            path = pool.file(NAME).with_name('network.json')
            state = policy.initial(NAME, manifest['automatic'])
            if os.path.lexists(path):
                require(policy.read(NAME, manifest['automatic']) == state)
            else:
                _write(path, host._json(state), mode=0o644)
        tmp.rename(dest)
        _fsync(host.STATE)


PROGRAM = Path(__file__).with_name('publisher_peer.py')


def compile_plan(data):
    from deployment import prepare_publisher as kit
    marker = host.CATALOG / NAME
    for folder in (host.CATALOG, marker, host.STATE, host.STATE / '.journal', host.UNITS):
        host._trusted(folder, True)
    ids = host._object(marker / '.bootstrap')
    require(ids == identities())
    pins = {}
    for unit in UNITS:
        blob = host._read(host.UNITS / unit)
        require(blob == (Path(__file__).resolve().parents[2] / 'deployment/systemd' / unit).read_bytes())
    for i, role in enumerate(ROLES[:2]):
        pins[role] = host._sha(PROGRAM.read_bytes())
        pins[role + '_unit'] = host._sha(host._read(host.UNITS / UNITS[i]))
    spec = specification(data, ids, pins)
    files, manifest = kit.render(spec)
    dest = host.STATE / NAME
    existing = os.path.lexists(dest)
    if existing:
        host._trusted(dest, True)
        require(all(host._read(dest / k.removeprefix('catalog/')) == blob for k, blob in files.items()))
    else:
        require(not host._created(require_index=True) and pool.bindings(NAME) == {})
        require(all(not any((TABLE / d).iterdir()) for d in ('hosts', 'versions', 'history')))
    return spec, files, manifest, existing


def slots_ready(manifest):
    return all(Path(row['socket']).is_socket() for row in manifest['origins'].values())


def activate(data, manifest):
    from components.system_runtime import managed_access as access
    host._systemctl('start', '--', *UNITS)
    require(host._status(NAME)[0] == 'active')
    scoped = dict(manifest, _route=dict(service='readiness', template=NAME,
                                        hostname=data['hostname'], intent='provider'))
    deadline = time.monotonic() + 4
    while True:
        try:
            require(slots_ready(manifest))
            reply = access._remote('readiness', scoped, data['request_id'])
            require(reply['ready'])
            access._proof('readiness', scoped, data['request_id'], reply['digest'], reply['revision'])
            return
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(.15)


def handle(data, database, epoch, journal):
    spec, files, manifest, existing = compile_plan(data)
    identity = {k: v for k, v in data.items() if k not in ('action', 'plan_id')}
    revision = host._sha(host._json([identity, epoch, spec, existing]))
    path = journal / '.bootstrap-plan'
    require(not os.path.lexists(journal / '.guard') and not any(journal.glob('*.pending'))
            and host._admission(database, data) == epoch)
    result = dict(request_id=data['request_id'])
    if data['action'] == 'host_publisher_preview':
        result.update(plan_id=secrets.token_hex(32), expires_at=int(time.time()) + 120)
        _write(path, host._json(dict(result, revision=revision)))
        return result
    plan = host._object(path)
    require(plan['revision'] == revision and plan['plan_id'] == data['plan_id']
            and time.time() < plan['expires_at'] and host._admission(database, data) == epoch)
    path.unlink()
    if not existing:
        materialize(data, spec, files, manifest)
    current, _ = host._descriptor(dict(data, action='host_route_publishers', operation='provider'))
    require(host._admission(database, data) == epoch)
    activate(data, current)
    return dict(result, status='ready')


if __name__ == '__main__':
    provision()
