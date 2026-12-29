"""Opt-in local TLS and sealed service tokens. No caller-selected names or endpoints."""
import os
import socket
import ssl
import subprocess
import time
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from components.system_runtime import managed_services as host
from deployment.component_store import _write, _fsync

require = host._require
PEM = serialization.Encoding.PEM


def _policy(manifest):
    p = manifest.get('security')
    require(type(p) is dict and p.keys() == {'dns_name', 'port', 'token'}
            and type(p['token']) is bool)
    if p['dns_name'] is None:
        require(p['port'] is None and p['token'])
    else:
        require(host._matches(host.LOCAL_DNS, p['dns_name'])
                and type(p['port']) is int and 1024 <= p['port'] <= 65535)
    return p


def _folder(name, create=False):
    require(host._matches(host.NAME, name))
    root = host.STATE / name
    host._trusted(host.STATE, True)
    host._trusted(root, True)
    path = root / '.security'
    if create and not os.path.lexists(path):
        path.mkdir(mode=0o700)
        _fsync(root)
    if os.path.lexists(path):
        require(not host._trusted(path, True).st_mode & 0o077)
    return path


def _private(path):
    require(not host._trusted(path).st_mode & 0o077)
    return host._read(path)


def _tokens(folder):
    file = folder / 'tokens.json'
    if not os.path.lexists(file):
        return dict(active=None, pending=None)
    require(not host._trusted(file).st_mode & 0o077)
    record = host._object(file)
    require(type(record) is dict and record.keys() == {'active', 'pending'})
    for field, value in record.items():
        if value is not None:
            require(type(value) is str)
            try:
                payload = Fernet(_private(folder / 'seal.key')).decrypt(value.encode())
            except InvalidToken:
                raise ValueError('managed_service_refused') from None
            require(payload.startswith(folder.parent.name.encode() + b'\0' + field.encode() + b'\0'))
    return record


def _seal(folder, field, token):
    return Fernet(_private(folder / 'seal.key')).encrypt(
        folder.parent.name.encode() + b'\0' + field.encode() + b'\0' + token).decode()


def stage_token(name, token):
    """Local operator only. Never dispatched by the Core socket."""
    require(host._matches(host.NAME, name) and type(token) is bytes and 1 <= len(token) <= 4096
            and all(33 <= c <= 126 for c in token))
    with host.release_mutation_lock():
        host._trusted(host.CATALOG, True)
        host._trusted(host.CATALOG / name, True)
        manifest = host._object(host.CATALOG / name / 'provider.json')
        require(manifest['scope'] == 'isolated-local-v1' and _policy(manifest)['token'])
        require(host._read(host.STATE / name / 'owner') == host._json(
            [name, manifest['binary'], manifest['unit'], manifest['version']]))
        require(not os.path.lexists(host.STATE / '.journal' / (name + '.pending')))
        _stage(_folder(name, create=True), token)


def _stage(folder, token):
    record = _tokens(folder)
    if not os.path.lexists(folder / 'seal.key'):
        _write(folder / 'seal.key', Fernet.generate_key())
    record['pending'] = _seal(folder, 'pending', token)
    # Consume all open forms before publishing a pending value, including
    # when the local operator won the race. Never replay after revocation.
    (folder / 'web.pem').unlink(missing_ok=True)
    _fsync(folder)
    _write(folder / 'tokens.json', host._json(record))


def web_credential(data, version, revision, epoch, database):
    """Under the mutation lock, after checking ownership, policy and fences."""
    prepare = data['action'] == 'host_prepare_credential'
    folder = _folder(data['service'], create=prepare)
    path = folder / 'web.pem'
    require(host._admission(database, data) == epoch)
    if prepare and not os.path.lexists(path):
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        _write(path, key.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    else:
        require(os.path.lexists(path))
        key = serialization.load_pem_private_key(_private(path), password=None)
        require(isinstance(key, rsa.RSAPrivateKey) and key.key_size == 3072)
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    now = int(time.time())
    expires = now + 300 if prepare else data['expires_at']
    require(now < expires <= now + 300)
    scope = [data[k] for k in ('module_id', 'service', 'requested_by_user_id', 'session_id', 'binding', 'request_id')]
    challenge = host._sha(host._json(['web-stage-v1', scope, epoch, revision, public.hex(), expires]))
    if prepare:
        return dict(request_id=data['request_id'], challenge=challenge, public_key=public.hex(),
                    expires_at=expires, version=version)
    require(data['challenge'] == challenge)
    token = key.decrypt(bytes.fromhex(data['wrapped']), padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=challenge.encode()))
    require(1 <= len(token) <= 318 and all(33 <= c <= 126 for c in token))
    require(host._admission(database, data) == epoch and time.time() < expires)
    _stage(folder, token)
    return dict(request_id=data['request_id'], status='staged')


def _make_pair(dns, issuer=None):
    key = ec.generate_private_key(ec.SECP256R1())
    ca = issuer is None
    signer = key if ca else issuer[1]
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Local CA ' + dns if ca else dns)])
    cert = (x509.CertificateBuilder().subject_name(subject).public_key(key.public_key())
            .issuer_name(subject if ca else issuer[0].subject).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=1825 if ca else 90))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=0 if ca else None), critical=True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, ca, ca, False, False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), critical=False))
    if ca:
        cert = cert.add_extension(x509.NameConstraints([x509.DNSName(dns)], [x509.DNSName('.' + dns)]), critical=True)
    else:
        cert = (cert.add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False))
    return cert.sign(signer, hashes.SHA256()).public_bytes(PEM) + key.private_bytes(
        PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _pair(path, dns, issuer=None):
    data = _private(path)
    try:
        cert = x509.load_pem_x509_certificate(data)
        key = serialization.load_pem_private_key(data, password=None)
        require(isinstance(key, ec.EllipticCurvePrivateKey) and key.public_key() == cert.public_key())
        cert.verify_directly_issued_by(issuer[0] if issuer else cert)
        ext = cert.extensions
        require(ext.get_extension_for_class(x509.BasicConstraints).value.ca == (issuer is None))
        if issuer:
            require(list(ext.get_extension_for_class(x509.SubjectAlternativeName).value) == [x509.DNSName(dns)]
                    and cert.not_valid_after_utc <= issuer[0].not_valid_after_utc)
        else:
            constraints = ext.get_extension_for_class(x509.NameConstraints).value
            require(constraints.permitted_subtrees == [x509.DNSName(dns)]
                    and constraints.excluded_subtrees == [x509.DNSName('.' + dns)])
    except (InvalidSignature, TypeError, UnsupportedAlgorithm, x509.ExtensionNotFound, x509.DuplicateExtension):
        raise ValueError('managed_service_refused') from None
    return cert, key


def _fingerprint(cert):
    return cert.fingerprint(hashes.SHA256()).hex()


def inspect(name, manifest, op, state, permitted):
    policy = _policy(manifest)
    dns = policy['dns_name']
    folder = _folder(name)
    record = _tokens(folder)
    active, pending = record['active'] is not None, record['pending'] is not None
    issuer = leaf = None
    if os.path.lexists(folder / 'issuer.pem'):
        require(dns is not None)
        issuer = _pair(folder / 'issuer.pem', dns)
    if os.path.lexists(folder / 'current.pem'):
        require(issuer is not None)
        leaf = _pair(folder / 'current.pem', dns, issuer)[0]
    if op in ('tls_issue', 'tls_renew'):
        require(dns is not None and (leaf is None) == (op == 'tls_issue'))
        require(state == 'inactive' or op == 'tls_renew' and 'restart' in permitted)
        if issuer:
            now = datetime.now(timezone.utc)
            require(issuer[0].not_valid_before_utc <= now < issuer[0].not_valid_after_utc - timedelta(days=90))
    elif op != 'security':
        require(policy['token'] and (pending if op == 'token_activate' else active or pending))
    status = dict(dns_name=dns, public_tls='unknown', issuer_sha256=_fingerprint(issuer[0]) if issuer else None,
                  certificate_sha256=_fingerprint(leaf) if leaf else None,
                  not_after=int(leaf.not_valid_after_utc.timestamp()) if leaf else None,
                  token_active=active, token_pending=pending)
    return status, host._sha(host._json([status, record]))


def _client(issuer):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=issuer.public_bytes(PEM).decode())
    return context


def _trial(path, dns, issuer, leaf):
    """Real TLS handshake in memory, before the atomic switch."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(path)
    a, b = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = _client(issuer).wrap_bio(a, b, server_hostname=dns)
    peer = server.wrap_bio(b, a, server_side=True)
    for _ in range(8):
        try:
            client.do_handshake()
            peer.do_handshake()
        except ssl.SSLWantReadError:
            try:
                peer.do_handshake()
            except ssl.SSLWantReadError:
                pass
            continue
        require(host._sha(client.getpeercert(binary_form=True)) == _fingerprint(leaf))
        return
    raise ValueError('managed_service_refused')


def _probe(policy, issuer, leaf):
    context = _client(issuer)
    deadline = time.monotonic() + 2
    while True:
        try:
            with socket.create_connection(('127.0.0.1', policy['port']), timeout=.6) as conn:
                with context.wrap_socket(conn, server_hostname=policy['dns_name']) as tls:
                    require(host._sha(tls.getpeercert(binary_form=True)) == _fingerprint(leaf))
                    return
        except ConnectionRefusedError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.08)


def _restart(name, policy, issuer, leaf):
    host._systemctl('restart', '--', host._unit(name))
    _probe(policy, issuer, leaf)
    require(host._status(name)[0] == 'active')


def execute(summary, manifest):
    name, op = summary['service'], summary['operation']
    policy = _policy(manifest)
    folder = _folder(name, create=True)
    if op in ('token_activate', 'token_revoke'):
        record = _tokens(folder)
        active = None
        if op == 'token_activate':
            payload = Fernet(_private(folder / 'seal.key')).decrypt(record['pending'].encode())
            active = _seal(folder, 'active', payload.split(b'\0', 2)[2])
        _write(folder / 'tokens.json', host._json(dict(active=active, pending=None)))
        return 'applied'

    dns = policy['dns_name']
    ca, current, candidate = (folder / f for f in ('issuer.pem', 'current.pem', 'candidate.pem'))
    if not os.path.lexists(ca):
        _write(ca, _make_pair(dns))
    issuer = _pair(ca, dns)
    _write(candidate, _make_pair(dns, issuer))
    try:
        leaf = _pair(candidate, dns, issuer)[0]
        _trial(candidate, dns, issuer[0], leaf)
        live = summary['state'] == 'active'
        if live:
            old = _pair(current, dns, issuer)[0]
            _probe(policy, issuer[0], old)
            _write(folder / 'previous.pem', _private(current))
        candidate.replace(current)
        _fsync(folder)
        if live:
            try:
                _restart(name, policy, issuer[0], leaf)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                _write(current, _private(folder / 'previous.pem'))
                _restart(name, policy, issuer[0], old)
                return 'unconfirmed' if isinstance(error, subprocess.TimeoutExpired) else 'restored'
    finally:
        candidate.unlink(missing_ok=True)
    return 'applied'


def main():
    import argparse
    import getpass
    import sys
    import warnings
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('stage-token', 'public-ca'))
    parser.add_argument('service')
    args = parser.parse_args()
    require(os.geteuid() == 0)
    if args.action == 'stage-token':
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            stage_token(args.service, getpass.getpass('Service token: ').encode())
    else:
        ca = _private(_folder(args.service) / 'issuer.pem')
        sys.stdout.buffer.write(x509.load_pem_x509_certificate(ca).public_bytes(PEM))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError, EOFError, Warning):
        raise SystemExit('Managed credential operation refused') from None
