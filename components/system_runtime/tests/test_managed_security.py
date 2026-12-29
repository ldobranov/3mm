"""Isolated provider, real cryptography; no external network or system changes."""
import json
import os
import socket
import sqlite3
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from components.system_runtime import managed_security as security
from components.system_runtime.tests.test_managed_services import host, provider, perform, prepare, request
from components.system_runtime.update_helper_client import UpdateHelperClient, UpdateHelperError

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local service filesystem and locking')


def publish(env):
    (env.source / 'provider.json').write_text(json.dumps(env.manifest))


@pytest.fixture
def local(provider):
    env = provider
    env.manifest['allow']['org.example.test'].append('security')
    env.manifest['security'] = dict(dns_name='unit.test', port=8443, token=True)
    publish(env)
    perform(env, 'install')
    env.folder = env.dest / '.security'
    return env


def query():
    data = request('security')
    data.pop('profile')
    return dict(data, action='host_security')


def status(env):
    return host.handle(query(), env.db)


@pytest.fixture
def extra_panel(provider, monkeypatch):
    env = provider
    env.manifest.update(scope=host.LAN_TLS, profiles={'blue':env.manifest['profiles']['blue']},
                        security=dict(dns_name='unit.local', port=18889, token=False),
                        allow={'org.example.test': sorted(host.LAN_OPS)})
    publish(env)
    monkeypatch.setattr(host, '_check_admin_fallback', lambda: None)
    perform(env, 'install')
    return env


def test_additive_panel_requires_reviewed_tls_and_working_fallback(extra_panel, monkeypatch):
    e = extra_panel
    with pytest.raises(ValueError):
        prepare(e, 'start')
    perform(e, 'tls_issue')
    first = prepare(e, 'start')
    # Rotate without issuing another plan: it is the changed certificate,
    # not a superseding preview, that has to invalidate the start.
    security.execute(dict(service='sample', operation='tls_renew', state='inactive'), e.manifest)
    with pytest.raises(ValueError):
        host.handle(first, e.db)
    assert not e.calls
    observed = []
    monkeypatch.setattr(security, '_probe', lambda tls, ca, leaf: observed.append(security._fingerprint(leaf)))
    perform(e, 'start')
    assert observed == [status(e)['certificate_sha256']]
    plan = prepare(e, 'stop')
    def offline():
        raise OSError()
    monkeypatch.setattr(host, '_check_admin_fallback', offline)
    with pytest.raises(OSError):
        host.handle(plan, e.db)
    assert e.state == 'active' and e.calls == ['start']
    assert status(e)['dns_name'] == 'unit.local'


def test_additive_panel_restart_requires_new_invocation(extra_panel, monkeypatch):
    e = extra_panel
    perform(e, 'tls_issue')
    monkeypatch.setattr(security, '_probe', lambda *args: None)
    perform(e, 'start')
    plan = prepare(e, 'restart')
    real = host._systemctl
    monkeypatch.setattr(host, '_systemctl', lambda op, *args: None if op == 'restart' else real(op, *args))
    assert host.handle(plan, e.db)['status'] == 'unconfirmed'


@pytest.mark.parametrize('bad', ['token', 'configure', 'tunnel_connect', 'guard', 'second-profile'])
def test_additive_panel_has_no_retargeting_or_external_control(extra_panel, bad):
    e = extra_panel
    if bad == 'token':
        e.manifest['security']['token'] = True
    elif bad == 'guard':
        e.manifest['guard'] = {}
    elif bad == 'second-profile':
        e.manifest['profiles']['green'] = host._sha(b'green')
    else:
        e.manifest['allow']['org.example.test'].append(bad)
    publish(e)
    with pytest.raises(ValueError):
        status(e)
    assert not e.calls


def wrap(data, env, token):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    info = host.handle(data, env.db)
    key = serialization.load_der_public_key(bytes.fromhex(info['public_key']))
    wrapped = key.encrypt(token, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                          algorithm=hashes.SHA256(), label=info['challenge'].encode()))
    return dict(data, action='host_stage_credential', challenge=info['challenge'],
                expires_at=info['expires_at'], wrapped=wrapped.hex())


def test_web_staging_opt_in_is_not_activation(local, monkeypatch):
    data = dict(query(), action='host_prepare_credential', operation='token_activate')
    assert status(local)['web_staging'] is False
    with pytest.raises(ValueError):
        host.handle(data, local.db)
    assert not local.folder.exists()
    local.manifest['allow']['org.example.test'].append('web_stage')
    publish(local)
    assert status(local)['web_staging'] is True
    secret = b'web-stage-private-value'
    stage = wrap(data, local, secret)
    client = UpdateHelperClient('/unused')
    monkeypatch.setattr(client, '_request', lambda payload, **kw: {'host': host.handle(payload, local.db)})
    assert client.managed_service(data)['version'] == '1.2.3'
    assert client.managed_service(query())['web_staging'] is True
    for bad in (dict(binding='1'*64), dict(request_id='0'*32), dict(wrapped='0'*768),
                dict(expires_at=1), dict(challenge='a'*64), dict(token='unsafe')):
        with pytest.raises(ValueError):
            host.handle(dict(stage, **bad), local.db)
    assert client.managed_service(stage) == dict(request_id=data['request_id'], status='staged')
    assert status(local)['token_pending'] and not status(local)['token_active'] and not local.calls
    assert not (local.folder / 'web.pem').exists()
    assert all(secret not in p.read_bytes() for p in host.STATE.rglob('*') if p.is_file())
    with pytest.raises(ValueError):
        host.handle(data, local.db)
    perform(local, 'token_activate')
    assert status(local)['token_active'] and not status(local)['token_pending']
    perform(local, 'token_revoke')
    host.handle(data, local.db)
    with pytest.raises(ValueError):
        host.handle(stage, local.db)


def test_web_staging_rechecks_authority_guard_and_provider(local):
    data = dict(query(), action='host_prepare_credential', operation='token_activate')
    allowed = local.manifest['allow']['org.example.test']
    allowed.append('web_stage')
    publish(local)
    stage = wrap(data, local, b'new-credential')
    for name in ('.guard', 'sample.pending'):
        fence = host.STATE / '.journal' / name
        fence.touch()
        with pytest.raises(ValueError):
            host.handle(stage, local.db)
        fence.unlink()
    for op in ('web_stage', 'token_activate', 'security'):
        index = allowed.index(op)
        allowed.remove(op)
        publish(local)
        with pytest.raises(ValueError):
            host.handle(stage, local.db)
        allowed.insert(index, op)
    publish(local)
    local.invocation = 'new'
    with pytest.raises(ValueError):
        host.handle(stage, local.db)
    local.invocation = ''
    with sqlite3.connect(local.db) as db:
        db.execute("UPDATE application_extension_installations SET authority_epoch='changed'")
    with pytest.raises(ValueError):
        host.handle(stage, local.db)
    assert not (local.folder / 'tokens.json').exists()


def test_issue_renew_and_sanitized_read(local, monkeypatch):
    assert status(local)['certificate_sha256'] is None and not local.folder.exists()
    perform(local, 'tls_issue')
    first = status(local)
    assert first['public_tls'] == 'unknown' and first['dns_name'] == 'unit.test'
    assert first['issuer_sha256'] and first['certificate_sha256']
    with pytest.raises(ValueError):
        prepare(local, 'tls_issue')
    data = perform(local, 'tls_renew')
    second = status(local)
    assert first['issuer_sha256'] == second['issuer_sha256']
    assert first['certificate_sha256'] != second['certificate_sha256']
    assert host.handle(data, local.db)['status'] == 'applied' and status(local)['certificate_sha256'] == second['certificate_sha256']
    assert not local.folder.stat().st_mode & 0o077
    assert all(not f.stat().st_mode & 0o077 for f in local.folder.iterdir())
    client = UpdateHelperClient(local.dest / 'unused', 2)
    payload = query()
    reply = dict(second, request_id=payload['request_id'])
    monkeypatch.setattr(client, '_request', lambda *a, **k: {'host': reply})
    assert client.managed_service(payload) == reply
    reply['key'] = 'sensitive'
    with pytest.raises(UpdateHelperError):
        client.managed_service(payload)


@pytest.mark.parametrize('bad', ['*.test', 'external.org', '127.0.0.1', 'a/b.test', '-host.local', 'xn--x.local', 'a.local\n'])
def test_operator_name_is_local_and_exact(local, bad):
    local.manifest['security']['dns_name'] = bad
    publish(local)
    with pytest.raises(ValueError):
        prepare(local, 'tls_issue')
    assert not local.folder.exists()


def test_refuse_substitution_and_revocation(local):
    for extra in ({'dns_name': 'other.test'}, {'token': 'secret'}, {'profile': 'green'}):
        with pytest.raises(ValueError):
            host.handle(dict(request('tls_issue'), **extra), local.db)
    plan = prepare(local, 'tls_issue')
    local.manifest['security']['dns_name'] = 'other.test'
    publish(local)
    with pytest.raises(ValueError):
        host.handle(plan, local.db)
    local.manifest['allow']['org.example.test'].remove('tls_issue')
    publish(local)
    with pytest.raises(ValueError):
        prepare(local, 'tls_issue')
    with sqlite3.connect(local.db) as db:
        db.execute('UPDATE sessions SET is_active=0')
    with pytest.raises(ValueError):
        status(local)
    assert not local.folder.exists()


@pytest.mark.parametrize('failure', ['name', 'key', 'issuer', 'expired'])
def test_bad_candidate_never_replaces_pair(local, monkeypatch, failure):
    perform(local, 'tls_issue')
    before = (local.folder / 'current.pem').read_bytes()
    make = security._make_pair

    def corrupt(dns, issuer):
        if failure == 'key':
            return make(dns, issuer).split(b'-----BEGIN PRIVATE KEY')[0] + before.split(b'-----END CERTIFICATE-----\n')[1]
        if failure == 'issuer':
            return make(dns)
        if failure == 'expired':
            from datetime import datetime, timedelta

            class Past(datetime):
                @classmethod
                def now(cls, tz):
                    return datetime.now(tz) - timedelta(days=100)

            monkeypatch.setattr(security, 'datetime', Past)
            return make(dns, issuer)
        return make('other.test', issuer)

    monkeypatch.setattr(security, '_make_pair', corrupt)
    assert host.handle(prepare(local, 'tls_renew'), local.db)['status'] == 'unconfirmed'
    assert (local.folder / 'current.pem').read_bytes() == before
    assert not (local.folder / 'candidate.pem').exists()


@pytest.mark.parametrize('failure', ['wrong_peer', 'timeout', 'failed_restore'])
def test_live_renew_requires_proven_restoration(local, monkeypatch, failure):
    perform(local, 'tls_issue')
    perform(local, 'start')
    before = status(local)['certificate_sha256']
    calls = []

    def probe(policy, issuer, leaf):
        calls.append(security._fingerprint(leaf))
        if len(calls) == 2:
            if failure == 'timeout':
                raise subprocess.TimeoutExpired('restart', 5)
            raise ssl.SSLError('unexpected leaf')
        if len(calls) == 3 and failure == 'failed_restore':
            raise OSError('unavailable')

    monkeypatch.setattr(security, '_probe', probe)
    plan = prepare(local, 'tls_renew')
    expected = 'restored' if failure == 'wrong_peer' else 'unconfirmed'
    assert host.handle(plan, local.db)['status'] == expected
    assert calls[0] == calls[2] == before != calls[1]
    assert status(local)['certificate_sha256'] == before
    assert local.calls == ['start', 'restart', 'restart']
    if expected == 'unconfirmed':
        with pytest.raises(ValueError):
            prepare(local, 'tls_renew')


def test_real_tls_probe_rejects_another_valid_leaf_of_same_issuer(local):
    perform(local, 'tls_issue')
    dns = 'unit.test'
    ca = security._pair(local.folder / 'issuer.pem', dns)
    issuer = ca[0]
    bundle = local.folder / 'current.pem'
    old = security._pair(bundle, dns, ca)[0]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(bundle)
    perform(local, 'tls_renew')
    new = security._pair(bundle, dns, ca)[0]
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(2)
        listener.settimeout(4)
        policy = dict(port=listener.getsockname()[1], dns_name=dns)

        def serve():
            for _ in range(2):
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(2)
                    with context.wrap_socket(conn, server_side=True):
                        pass

        with ThreadPoolExecutor(max_workers=1) as pool:
            peer = pool.submit(serve)
            security._probe(policy, issuer, old)
            with pytest.raises(ValueError):
                security._probe(policy, issuer, new)
            peer.result(timeout=5)


def test_tokens_sealed_and_bound_to_approved_stage(local):
    first, second = b'secret-value-1', b'secret-value-2'
    security.stage_token('sample', first)
    assert status(local)['token_pending'] and not status(local)['token_active']
    plan = prepare(local, 'token_activate')
    security.stage_token('sample', second)
    with pytest.raises(ValueError):
        host.handle(plan, local.db)
    perform(local, 'token_activate')
    assert status(local)['token_active'] and not status(local)['token_pending']
    for path in host.STATE.rglob('*'):
        if path.is_file():
            assert first not in path.read_bytes() and second not in path.read_bytes()
    security.stage_token('sample', first)
    perform(local, 'token_revoke')
    assert not status(local)['token_active'] and not status(local)['token_pending']
    with pytest.raises(ValueError):
        prepare(local, 'token_activate')


def test_optional_methods_and_restart_are_independently_authorized(local):
    p = local.manifest['security']
    p.update(dns_name=None, port=None)
    publish(local)
    with pytest.raises(ValueError):
        prepare(local, 'tls_issue')
    assert status(local)['dns_name'] is None
    p.update(dns_name='unit.local', port=8443, token=False)
    publish(local)
    with pytest.raises(ValueError):
        security.stage_token('sample', b'dummy-token')
    perform(local, 'tls_issue')
    perform(local, 'start')
    local.manifest['allow']['org.example.test'].remove('restart')
    publish(local)
    with pytest.raises(ValueError):
        prepare(local, 'tls_renew')
    assert local.calls == ['start']


def test_slot_or_service_substitution_fails(local):
    security.stage_token('sample', b'dummy-token')
    record = security._tokens(local.folder)
    file = local.folder / 'tokens.json'
    file.write_text(json.dumps(dict(active=record['pending'], pending=None)))
    with pytest.raises(ValueError):
        status(local)
    file.write_text(json.dumps(record))
    other = local.dest.rename(host.STATE / 'other')
    with pytest.raises(ValueError):
        security._tokens(other / '.security')


@pytest.mark.parametrize('bad', ['directory', 'mode', 'symlink', 'corrupt'])
def test_unsafe_storage_is_not_used(local, bad):
    security.stage_token('sample', b'dummy-token')
    file = local.folder / 'seal.key'
    if bad == 'directory':
        local.folder.chmod(0o755)
    elif bad == 'mode':
        file.chmod(0o644)
    elif bad == 'symlink':
        file.symlink_to(file.rename(local.folder / 'other'))
    else:
        file.write_bytes(security.Fernet.generate_key())
    with pytest.raises(ValueError):
        prepare(local, 'token_activate')
