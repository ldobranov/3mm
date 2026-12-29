"""Neutral managed provider. No real system units, package manager or external network."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from components.system_runtime import managed_services as host
from deployment.component_store import release_mutation_lock

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local service filesystem and locking')


@pytest.fixture
def provider(tmp_path, monkeypatch):
    for name in ('STATE', 'CATALOG', 'UNITS'):
        path = tmp_path / name
        path.mkdir(mode=0o755)
        monkeypatch.setattr(host, name, path)
    monkeypatch.setattr(host, 'release_mutation_lock', lambda: release_mutation_lock(tmp_path / 'lock'))
    source = host.CATALOG / 'sample'
    source.mkdir(mode=0o755)
    unit = host.UNITS / host._unit('sample')
    unit.write_bytes(b'neutral unit')
    (source / 'program').write_bytes(b'portable program')
    (source / 'check').write_bytes(b'checker')
    for profile in ('blue', 'green'):
        (source / (profile + '.conf')).write_text(profile)
    manifest = dict(version='1.2.3', binary=host._sha(b'portable program'), unit=host._sha(unit.read_bytes()),
                    scope='isolated-local-v1', check=host._sha(b'checker'), default='blue',
                    profiles={p: host._sha(p.encode()) for p in ('blue', 'green')}, allow={'org.example.test': list(host.OPS)})
    (source / 'provider.json').write_text(json.dumps(manifest))
    db = tmp_path / 'current.db'
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE users(id, role, is_blocked, token_version);
            INSERT INTO users VALUES(1, 'admin', 0, 3);
            CREATE TABLE sessions(id, user_id, is_active, created_at, expires_at);
            INSERT INTO sessions VALUES(4, 1, 1, 'now', NULL);
            CREATE TABLE application_extension_installations(module_id, instance_id, authority_mode, authority_epoch,
                authority_incarnation, module_package_id, enabled, status);
            INSERT INTO application_extension_installations VALUES('org.example.test','app','managed','epoch','inc',5,1,'active');
        """)
    env = SimpleNamespace(source=source, unit=unit, db=db, dest=host.STATE/'sample', manifest=manifest,
                          state='inactive', calls=[], invocation='')

    def systemctl(op, *args):
        assert args[-2:] == ('--', '3mm-managed-sample.service')
        if op == 'show':
            return (f'Id={args[-1]}\nActiveState={env.state}\nFragmentPath={unit}\nLoadState=loaded\n'
                    f'DropInPaths=\nNeedDaemonReload=no\nTransient=no\nUser=nobody\nInvocationID={env.invocation}').encode()
        env.calls.append(op)
        if op != 'reload':
            env.state = 'inactive' if op == 'stop' else 'active'
            env.invocation = uuid.uuid4().hex

    monkeypatch.setattr(host, '_systemctl', systemctl)
    monkeypatch.setattr(host, '_check', lambda path, digest, candidate: None)
    return env


def request(op, profile=None):
    return dict(action='host_preview', requested_by_user_id=1, session_id=4, binding='c'*64,
                service='sample', module_id='org.example.test', operation=op, profile=profile, request_id=uuid.uuid4().hex)


def prepare(env, op, profile=None):
    data = request(op, profile)
    result = host.handle(data, env.db)
    assert result['operation'] == op and result['service'] == 'sample'
    return dict(data, action='host_apply', plan_id=result['plan_id'])


def perform(env, op, profile=None):
    apply = prepare(env, op, profile)
    assert host.handle(apply, env.db)['status'] == 'applied'
    return apply


def test_exact_lifecycle_receipt_and_no_reexecution(provider):
    env = provider
    data = prepare(env, 'install')
    assert not env.dest.exists()
    assert host.handle(data, env.db)['status'] == 'applied'
    assert (env.dest / 'program').read_bytes() == b'portable program'
    assert not env.calls
    perform(env, 'start')
    change = perform(env, 'configure', 'green')
    assert (env.dest / 'current.conf').read_bytes() == b'green'
    assert (env.dest / 'previous.conf').read_bytes() == b'blue'
    assert host.handle(change, env.db)['status'] == 'applied'
    receipt = {k:v for k,v in change.items() if k not in ('profile', 'plan_id')}
    receipt['action'] = 'host_receipt'
    assert host.handle(receipt, env.db)['status'] == 'applied'
    with pytest.raises(ValueError):
        host.handle(dict(receipt, binding='d'*64), env.db)
    perform(env, 'restart')
    perform(env, 'stop')
    assert env.calls == ['start', 'reload', 'restart', 'stop']


@pytest.mark.parametrize('fault', ['expired', 'changed_unit', 'bad_hash', 'symlink', 'writable', 'scope', 'session',
                                   'app', 'role', 'actor', 'request', 'plan', 'foreign', 'external', 'invalid'])
def test_refuse_before_install(provider, monkeypatch, fault):
    env = provider
    data = prepare(env, 'install')
    if fault == 'expired':
        now = host.time.time()
        monkeypatch.setattr(host.time, 'time', lambda: now + 121)
    if fault == 'changed_unit': env.unit.write_bytes(b'other')
    if fault == 'bad_hash': (env.source / 'program').write_text('different')
    if fault == 'symlink':
        (env.source / 'program').unlink()
        (env.source / 'program').symlink_to(env.unit)
    if fault == 'writable': env.source.chmod(0o777)
    if fault == 'scope': data['module_id'] = 'org.other'
    if fault in ('session', 'app', 'role'):
        with sqlite3.connect(env.db) as db:
            db.execute({'session': 'UPDATE sessions SET is_active=0', 'app': "UPDATE application_extension_installations SET authority_epoch='next'",
                        'role': "UPDATE users SET role='user'"}[fault])
    if fault == 'actor': data['binding'] = 'd'*64
    if fault == 'request': data['request_id'] = 'e'*32
    if fault == 'plan': data['plan_id'] = 'e'*64
    if fault == 'foreign': env.dest.mkdir()
    if fault == 'external': env.state = 'active'
    if fault == 'invalid': data['shell'] = 'bad'
    with pytest.raises((OSError, ValueError, KeyError)):
        host.handle(data, env.db)
    assert not env.calls and not (env.dest / 'program').exists()


@pytest.mark.parametrize('outcome', ['validator', 'reload', 'uncertain', 'revoked', 'changed'])
def test_change_failure_and_recovery(provider, monkeypatch, outcome):
    env = provider
    perform(env, 'install')
    perform(env, 'start')
    change = prepare(env, 'configure', 'green')
    original = host._systemctl

    def control(op, *args):
        if op == 'reload' and (outcome == 'uncertain' or (env.dest/'current.conf').read_bytes() == b'green'):
            raise subprocess.CalledProcessError(1, 'secret')
        return original(op, *args)

    def validate(*args):
        if outcome == 'changed':
            env.invocation = uuid.uuid4().hex
        if outcome == 'validator':
            raise subprocess.CalledProcessError(1, 'secret')
        if outcome == 'revoked':
            with sqlite3.connect(env.db) as db:
                db.execute('UPDATE sessions SET is_active=0')

    monkeypatch.setattr(host, '_systemctl', control)
    monkeypatch.setattr(host, '_check', validate)
    if outcome in ('validator', 'revoked', 'changed'):
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            host.handle(change, env.db)
        assert not (env.dest/'previous.conf').exists()
    else:
        status = 'unconfirmed' if outcome == 'uncertain' else 'restored'
        assert host.handle(change, env.db)['status'] == status
        assert host.handle(change, env.db)['status'] == status
        if outcome == 'uncertain':
            with pytest.raises(ValueError):
                prepare(env, 'stop')
    assert (env.dest/'current.conf').read_bytes() == b'blue'


def test_foreign_socket_peer_never_reaches_service(provider, monkeypatch):
    from components.system_runtime import update_helper
    monkeypatch.setattr(update_helper, '_service_ids', lambda *args: (100, 100))
    monkeypatch.setattr(host, 'handle', lambda *a: pytest.fail('must not dispatch'))
    for uid in (None, 99, True):
        reply = update_helper._handle_request(request('install'), relational_peer_uid=uid,
            stage_root=provider.dest, state_root=provider.dest, allowlist=provider.dest, status_file=provider.dest)
        assert reply == {'ok': False, 'error': 'managed_service_unavailable'}
