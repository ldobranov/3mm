"""Recovery and authorization exercises with an isolated reversible peer."""
import array
import json
import os
import shutil
import socket
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from components.system_runtime import managed_access as access, managed_security as security
from components.system_runtime.tests.test_managed_services import host, provider, perform, prepare, request

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local service filesystem and locking')
_socket_exchange = access._exchange


def publish(env):
    (env.source / 'provider.json').write_text(json.dumps(env.manifest))


def observe(env):
    payload = request('provider')
    payload.pop('profile')
    return host.handle(dict(payload, action='host_provider'), env.db)


def receipt(env, data):
    return host.handle(dict({k: v for k, v in data.items() if k not in ('profile', 'plan_id')},
                            action='host_receipt'), env.db)


@pytest.fixture
def guarded(provider, monkeypatch):
    env = provider
    env.manifest['allow']['org.example.test'].append('provider')
    env.manifest['guard'] = dict(operation='tunnel_connect', target='sample-lab', adapter_uid=1001, observer_uid=1002)
    env.manifest['security'] = dict(dns_name=None, port=None, token=True)
    publish(env)
    perform(env, 'install')
    env.state = 'active'
    security.stage_token('sample', b'test-secret')
    perform(env, 'token_activate')
    env.profiles = env.manifest['profiles']
    env.view = dict(digest=env.profiles['blue'], revision='a'*64, ready=False, outcome='original')
    env.fail = None
    env.events = []
    env.marker = host.STATE / '.journal' / '.guard'
    monkeypatch.setattr(access, '_worker', SimpleNamespace(is_alive=lambda: True))

    def peer(name, manifest, role, payload):
        assert name == 'sample'
        method = payload['method']
        env.events.append(method)
        if role == 'observer':
            assert method == 'probe'
            answer = dict(digest=payload['digest'], revision=payload['revision'], independent=True,
                          management=True, allowed=True, denied=True, tls=True)
            if env.fail == 'stale':
                answer['revision'] = 'e'*64
            if env.fail in answer and payload['digest'] == env.profiles['green']:
                answer[env.fail] = False
            if env.fail == 'missing':
                raise OSError()
            return answer
        if method in ('apply', 'restore'):
            assert env.marker.exists() and payload['expected'] == env.view['revision']
            if method == 'restore' and env.fail == 'compensation':
                raise OSError()
            env.view.update(digest=payload['desired'], revision=('b' if method == 'apply' else 'c')*64,
                            ready=True, outcome='changed' if method == 'apply' else 'restored')
            if method == 'apply' and env.fail == 'lost':
                raise OSError()
            if method == 'apply' and env.fail == 'unknown':
                env.view.update(outcome='unknown')
        return env.view.copy()

    monkeypatch.setattr(access, '_exchange', peer)
    return env


def change(env):
    return prepare(env, env.manifest['guard']['operation'], 'green')


def routes(env, service=None):
    from components.system_runtime.update_helper_client import UpdateHelperClient
    data = request('provider')
    del data['profile']
    client = UpdateHelperClient(None)
    client._request = lambda payload, expected_status: {'host': host.handle(payload, env.db)}
    return client.managed_service(dict(data, action='host_routes', service=service))


def test_routes_on_unprovisioned_host_and_revocation(provider, monkeypatch):
    monkeypatch.setattr(host, 'CATALOG', host.CATALOG / 'absent')
    monkeypatch.setattr(host, 'STATE', host.STATE / 'absent')
    assert routes(provider)['routes'] == []
    assert not host.STATE.exists() and not host.CATALOG.exists()

    def revoke(data):
        with sqlite3.connect(provider.db) as db:
            db.execute("UPDATE application_extension_installations SET authority_epoch='next'")
        return []

    monkeypatch.setattr(host, '_routes', revoke)
    with pytest.raises(ValueError):
        routes(provider)


def test_three_dynamic_routes_only_observe_selected_and_rollback_one(guarded, monkeypatch):
    e = guarded
    e.manifest['guard'].update(operation='route_change', target='sample-route')
    e.manifest['display'] = dict(label_key='routes.sample', description_key='routes.help',
                                 profiles={'amber': 'routes.maintenance'})
    e.profiles['amber'] = host._sha(b'custom')
    (e.source / 'amber.conf').write_bytes(b'custom')
    e.view['ready'] = True
    publish(e)
    peer = access._exchange
    seen = []

    def exchange(name, manifest, role, payload):
        seen.append((name, payload['method']))
        if name == 'sample':
            return peer(name, manifest, role, payload)
        if role == 'observer':
            raise OSError()
        assert payload['method'] == 'inspect'
        return dict(e.view, digest=e.profiles['green'])

    monkeypatch.setattr(access, '_exchange', exchange)
    monkeypatch.setattr(host, '_status', lambda name: ('active', 'fixture'))
    for name in ('alpha', 'delta'):
        directory = shutil.copytree(e.source, host.CATALOG / name)
        (directory / 'amber.conf').unlink()
        descriptor = dict(e.manifest, guard=dict(e.manifest['guard'], target=name + '-route'),
                          profiles={p: e.profiles[p] for p in ('blue', 'green')})
        del descriptor['display']
        (directory / 'provider.json').write_text(json.dumps(descriptor))
        (host.UNITS / host._unit(name)).write_bytes(e.unit.read_bytes())
        dest = shutil.copytree(e.dest, host.STATE / name, ignore=shutil.ignore_patterns('.security'))
        (dest / 'owner').write_bytes(host._json([name, descriptor['binary'], descriptor['unit'], descriptor['version']]))

    def plans():
        return {p.name: p.read_bytes() for p in e.marker.parent.glob('*.plan')}

    before = plans()
    rows = routes(e)['routes']
    assert [r['service'] for r in rows] == ['alpha', 'delta', 'sample'] and not seen
    assert rows[0]['label_key'] is None and len(rows[0]['profiles']) == 2
    assert rows[2]['profiles'][0] == dict(id='amber', label_key='routes.maintenance')
    assert rows[2]['description_key'] == 'routes.help'
    assert routes(e, 'alpha')['observer_ready'] is False
    assert seen == [('alpha', 'inspect'), ('alpha', 'probe')]
    with pytest.raises(OSError):
        host.handle(dict(request('route_change', 'blue'), service='alpha'), e.db)
    status = routes(e, 'sample')
    assert status['observer_ready'] and status['profile'] == 'blue'
    assert plans() == before
    plan = prepare(e, rows[2]['operation'], rows[2]['profiles'][0]['id'])
    result = host.handle(plan, e.db)
    assert result['status'] == 'pending' and routes(e, 'sample')['profile'] == 'amber'
    with pytest.raises(ValueError):
        host.handle(dict(request('route_change', 'blue'), service='delta'), e.db)
    monkeypatch.setattr(host.time, 'time', lambda: result['deadline'])
    access.poll()
    assert receipt(e, plan)['status'] == 'restored' and routes(e, 'sample')['profile'] == 'blue'
    assert [x for x in seen if x[1] in ('apply', 'restore')] == [('sample', 'apply'), ('sample', 'restore')]


@pytest.mark.parametrize('bad', ['other-app', 'read-only', 'no-read', 'tunnel', 'symlink', 'pin', 'label'])
def test_catalog_does_not_disclose_unapproved_or_invalid_routes(guarded, bad):
    e = guarded
    e.manifest['guard']['operation'] = 'route_change'
    if bad == 'other-app':
        e.manifest['allow'] = {'org.example.other': ['provider', 'route_change']}
    if bad in ('read-only', 'no-read'):
        e.manifest['allow']['org.example.test'] = ['provider' if bad == 'read-only' else 'route_change']
    if bad == 'tunnel':
        e.manifest['guard']['operation'] = 'tunnel_connect'
    if bad == 'label':
        e.manifest['display'] = {'label_key': 'https://not-allowed'}
    if bad == 'pin':
        (e.source / 'green.conf').write_bytes(b'other')
    publish(e)
    if bad == 'symlink':
        original = e.source.rename(host.CATALOG / '.original')
        e.source.symlink_to(original)
    assert routes(e)['routes'] == []
    with pytest.raises((KeyError, ValueError)):
        routes(e, 'sample')
    assert not e.events


@pytest.fixture
def isolated(guarded):
    e = guarded
    e.manifest['guard']['isolated_first_connect'] = e.view['revision']
    e.view['ready'] = True
    e.fail = 'missing'
    publish(e)
    return e


def test_isolated_first_link_needs_explicit_confirmation_and_no_replay(isolated, monkeypatch):
    e = isolated
    peer = access._exchange
    starting = []

    def delayed(name, manifest, role, payload):
        view = peer(name, manifest, role, payload)
        if payload['method'] == 'inspect' and view['outcome'] == 'changed' and not starting:
            starting.append(True)
            view['ready'] = False
        return view

    monkeypatch.setattr(access, '_exchange', delayed)
    plan = change(e)
    assert host.handle(plan, e.db)['status'] == 'pending'
    assert starting and e.marker.exists()
    access.poll()
    assert receipt(e, plan)['status'] == 'pending'
    assert host.handle(dict(plan, action='host_confirm'), e.db)['status'] == 'applied'
    assert host.handle(plan, e.db)['status'] == 'applied'
    assert 'probe' not in e.events and e.events.count('apply') == 1
    e.view['outcome'] = 'original'
    with pytest.raises(OSError):
        prepare(e, 'tunnel_connect', 'blue')
    assert e.events[-1] == 'probe'


@pytest.mark.parametrize('fault', ['expired', 'restart', 'lost-link', 'no-start'])
def test_first_link_recovers_and_cannot_reuse_exception(isolated, monkeypatch, fault):
    e = isolated
    initial = e.view.copy()
    plan = change(e)
    if fault == 'no-start':
        peer = access._exchange

        def offline(*args):
            view = peer(*args)
            if view['outcome'] == 'changed':
                view['ready'] = False
            return view

        monkeypatch.setattr(access, '_exchange', offline)
        monkeypatch.setattr(access, 'FIRST_READY_WAIT', 0)
        assert host.handle(plan, e.db)['status'] == 'restored'
    else:
        result = host.handle(plan, e.db)
        assert result['status'] == 'pending'
        if fault == 'expired':
            monkeypatch.setattr(access.time, 'time', lambda: result['deadline'])
        elif fault == 'restart':
            monkeypatch.setattr(access, '_generation', 'new-helper')
        else:
            e.view['ready'] = False
        access.poll()
    assert receipt(e, plan)['status'] == 'restored'
    assert e.events.count('apply') == e.events.count('restore') == 1
    assert e.view['digest'] == initial['digest'] and not e.marker.exists()
    e.view.update(initial)  # Even a reset provider ledger is not a new service.
    with pytest.raises(OSError):
        change(e)
    assert e.events[-1] == 'probe'


@pytest.mark.parametrize('fault', ['missing', 'revision', 'not-ready', 'wrong-verb',
                                   'bad-pin', 'unknown', 'extra-profile', 'reverse'])
def test_no_implicit_first_link_on_missing_proof(isolated, fault):
    e = isolated
    guard = e.manifest['guard']
    if fault == 'missing':
        del guard['isolated_first_connect']
    elif fault == 'revision':
        e.view['revision'] = 'e'*64
    elif fault == 'not-ready':
        e.view['ready'] = False
    elif fault == 'wrong-verb':
        guard['operation'] = 'route_change'
    elif fault == 'bad-pin':
        guard['isolated_first_connect'] = True
    elif fault == 'unknown':
        e.view['outcome'] = 'unknown'
    elif fault == 'extra-profile':
        e.profiles['red'] = 'f'*64
    else:
        e.view['digest'] = e.profiles['green']
    publish(e)
    with pytest.raises((ValueError, OSError)):
        prepare(e, guard['operation'], 'blue' if fault == 'reverse' else 'green')
    assert 'apply' not in e.events and not e.marker.exists()
    if fault in ('missing', 'revision', 'reverse'):
        assert e.events[-1] == 'probe'


@pytest.mark.parametrize('operation', host.GUARD_OPERATIONS)
def test_independent_approval_and_confirmation(guarded, operation):
    e = guarded
    e.manifest['guard']['operation'] = operation
    publish(e)
    assert observe(e)['ready'] is False
    for other in set(host.EXTERNAL + ('configure',)) - {operation}:
        with pytest.raises(ValueError):
            prepare(e, other, 'green')
    for bypass in ('stop', 'restart'):
        with pytest.raises(ValueError):
            prepare(e, bypass)
    plan = change(e)
    result = host.handle(plan, e.db)
    assert result['status'] == 'pending' and result['deadline'] > host.time.time()
    assert receipt(e, plan) == host.handle(plan, e.db) == result
    assert e.events.count('apply') == 1
    assert observe(e)['profile'] == 'green'
    with pytest.raises(ValueError):
        prepare(e, 'token_revoke')
    confirm = dict(plan, action='host_confirm')
    for bad in (dict(binding='d'*64), dict(profile='blue'), dict(plan_id='4'*64)):
        with pytest.raises(ValueError):
            host.handle(dict(confirm, **bad), e.db)
    assert host.handle(confirm, e.db)['status'] == 'applied'
    access.poll()
    assert not e.marker.exists() and receipt(e, plan)['status'] == 'applied'
    assert e.events.count('apply') == 1 and 'restore' not in e.events


@pytest.mark.parametrize('fault', ['missing', 'stale', 'worker', 'policy', 'credential', 'revoked', 'drift'])
def test_never_mutate_without_preconditions(guarded, fault, monkeypatch):
    e = guarded
    plan = change(e)
    e.fail = fault
    if fault == 'worker':
        monkeypatch.setattr(access, '_worker', None)
    if fault == 'policy':
        e.manifest['allow']['org.example.test'].remove('tunnel_connect')
        publish(e)
    if fault == 'credential':
        perform(e, 'token_revoke')
    if fault == 'revoked':
        with sqlite3.connect(e.db) as db:
            db.execute('UPDATE sessions SET is_active=0')
    if fault == 'drift':
        e.view['revision'] = 'f'*64
    with pytest.raises((OSError, ValueError)):
        host.handle(plan, e.db)
    assert 'apply' not in e.events


@pytest.mark.parametrize('fault', ['expired', 'restart', 'management', 'tls', 'allowed', 'denied', 'independent',
                                   'lost', 'unknown', 'compensation', 'concurrent', 'stale', 'revoked'])
def test_recovery_without_client_or_duplicate_effect(guarded, monkeypatch, fault):
    e = guarded
    plan = change(e)
    if fault in ('lost', 'unknown'):
        e.fail = fault
    host.handle(plan, e.db)
    e.fail = fault
    if fault in ('restart', 'compensation', 'concurrent', 'revoked'):
        monkeypatch.setattr(access, '_generation', 'new-process')
    if fault == 'expired':
        now = host.time.time()
        monkeypatch.setattr(host.time, 'time', lambda: now + 100)
    if fault == 'concurrent':
        e.view['revision'] = 'c'*64
    if fault == 'revoked':
        with sqlite3.connect(e.db) as db:
            db.execute("UPDATE application_extension_installations SET authority_epoch='next'")
        with pytest.raises(ValueError):
            host.handle(dict(plan, action='host_confirm'), e.db)
    access.poll()
    access.poll()
    uncertain = fault in ('concurrent', 'unknown', 'compensation', 'stale')
    assert receipt(e, plan)['status'] == ('unconfirmed' if uncertain else 'restored')
    assert e.events.count('apply') == 1 and e.events.count('restore') <= 1
    assert (e.marker.parent / 'sample.pending').exists() == uncertain
    if not uncertain:
        assert e.view['digest'] == e.profiles['blue']
    if fault == 'concurrent':
        assert 'restore' not in e.events


@pytest.mark.parametrize('witness_lost', [False, True])
def test_reopening_after_interruption_never_replays_or_confirms_the_change(guarded, witness_lost):
    e = guarded
    plan = change(e)
    assert host.handle(plan, e.db)['status'] == 'pending'
    # The connector is still running. Only the independent channel detects
    # that the allowed route is lost, or cannot verify either route at all.
    assert e.view['ready']
    e.fail = 'missing' if witness_lost else 'allowed'
    access.poll()
    assert e.view['digest'] == e.profiles['blue']
    assert e.events.count('restore') == 1
    expected = {'status': 'unconfirmed' if witness_lost else 'restored',
                'request_id': plan['request_id']}
    e.fail = None
    events = e.events.copy()
    assert receipt(e, plan) == expected
    assert host.handle(plan, e.db) == expected
    with pytest.raises(ValueError):
        host.handle(dict(plan, action='host_confirm'), e.db)
    assert receipt(e, plan) == expected
    assert e.events == events
    if witness_lost:
        # A late reply or a new ID cannot override an unverified recovery.
        with pytest.raises(ValueError):
            change(e)
        assert e.events == events


def test_local_configuration_reloaded_from_durable_preimage(guarded, monkeypatch):
    e = guarded
    e.manifest['guard'].update(operation='configure', adapter_uid=None)
    publish(e)
    plan = change(e)
    assert host.handle(plan, e.db)['status'] == 'pending'
    assert (e.dest / 'current.conf').read_bytes() == b'green'
    monkeypatch.setattr(access, '_generation', 'new-helper')
    access.poll()
    assert (e.dest / 'current.conf').read_bytes() == b'blue'
    assert e.calls == ['reload', 'reload']
    assert receipt(e, plan)['status'] == 'restored'


@pytest.fixture
def creator(guarded, monkeypatch):
    e = guarded
    e.manifest['guard']['operation'] = 'route_change'
    e.manifest['route_suffix'] = 'apps.example.test'
    e.profiles['orange'] = host._sha(b'orange')
    (e.source / 'orange.conf').write_bytes(b'orange')
    publish(e)
    e.view['ready'] = True
    e.states = {}
    peer = access._exchange

    def exchange(name, manifest, role, payload):
        context = manifest['_route']
        assert context['service'] == name and context['template'] == 'sample'
        if 'route_suffix' in manifest:
            assert context['hostname'] == name + '.' + manifest['route_suffix']
        else:
            e.hostnames.append(context['hostname'])
        e.view = e.states.setdefault(name, dict(digest=e.profiles['blue'], revision='a'*64, ready=True, outcome='original'))
        if payload['method'] == 'inspect' and e.view.get('outcome') == 'changed' and not e.marker.exists():
            e.view['outcome'] = 'original'
        return peer('sample', manifest, role, payload)

    monkeypatch.setattr(access, '_exchange', exchange)
    from components.system_runtime.update_helper_client import UpdateHelperClient
    client = UpdateHelperClient(None)
    client._request = lambda payload, expected_status: {'host': host.handle(payload, e.db)}
    e.call = client.managed_service
    return e


def new_route(name='north'):
    return dict(request('route_create', 'green'), service=name, template='sample')


@pytest.fixture
def publisher(creator):
    e = creator
    e.hostnames = []
    del e.manifest['route_suffix']
    e.manifest['route_domains'] = [dict(domain='example.org', apex=True, subdomains=False),
                                    dict(domain='apps.example.net', apex=False, subdomains=True)]
    publish(e)
    return e


def publication(hostname='example.org', service='front'):
    return dict(new_route(service), operation='route_publish', hostname=hostname)


def test_publish_catalog_exact_binding_and_later_switch(publisher):
    e = publisher
    read = request('provider')
    del read['profile']
    read.update(service=None, action='host_route_publishers')
    row, = e.call(read)['routes']
    assert row['domains'] == e.manifest['route_domains'] and row['operation'] == 'route_publish'
    assert [p['id'] for p in row['profiles']] == ['green', 'orange']
    assert not e.call(dict(read, action='host_route_templates'))['routes'] and not e.events
    data = publication()
    plan = e.call(data)
    assert plan['hostname'] == 'example.org' and plan['previous'] == 'blue'
    apply = dict(data, action='host_apply', plan_id=plan['plan_id'])
    with pytest.raises(ValueError):
        e.call(dict(apply, hostname='wrong.apps.example.net'))
    assert e.call(apply)['status'] == 'pending'
    keep = dict(apply, action='host_confirm')
    with pytest.raises(ValueError):
        e.call(dict(keep, hostname='other.apps.example.net'))
    assert e.call(keep)['status'] == 'applied'
    with pytest.raises(ValueError):
        e.call(keep)
    assert e.call(dict(read, action='host_receipt', service='front', operation='route_publish',
                       request_id=data['request_id']))['status'] == 'applied'
    assert e.events.count('apply') == 1
    with pytest.raises(ValueError):
        e.call(publication(service='duplicate'))
    assert routes(e)['routes'][0]['hostname'] == 'example.org'
    assert routes(e, 'front')['observer_ready']
    switch = dict(request('route_change', 'orange'), service='front')
    plan = e.call(switch)
    assert plan['hostname'] == 'example.org' and set(e.hostnames) == {'example.org'}
    assert e.call(dict(switch, action='host_apply', plan_id=plan['plan_id']))['status'] == 'pending'
    assert e.call(dict(switch, action='host_confirm', plan_id=plan['plan_id']))['status'] == 'applied'
    assert routes(e, 'front')['profile'] == 'orange'


@pytest.mark.parametrize('bad', ['x.example.org', 'apps.example.net', 'a.b.apps.example.net', 'evilapps.example.net',
                                 'Example.org', 'https://example.org', 'example.org:8080', 'xn--x.apps.example.net',
                                 '*.apps.example.net', 'example.org.', '127.0.0.1', 'a'*64+'.apps.example.net'])
def test_non_delegated_host_is_refused_before_any_peer(publisher, bad):
    with pytest.raises(ValueError):
        publisher.call(publication(bad))
    assert not publisher.events


@pytest.mark.parametrize('reason', ['timeout', 'tls', 'changed-policy', 'grant', 'conflict'])
def test_publish_refusal_and_restore(publisher, monkeypatch, reason):
    e = publisher
    data = publication('2-books.apps.example.net')
    plan = e.call(data)
    apply = dict(data, action='host_apply', plan_id=plan['plan_id'])
    if reason in ('changed-policy', 'grant', 'conflict'):
        if reason == 'changed-policy':
            e.manifest['route_domains'].pop()
        if reason == 'grant':
            e.manifest['allow']['org.example.test'].remove('route_publish')
        if reason == 'conflict':
            e.states['front']['digest'] = e.profiles['orange']
        publish(e)
        with pytest.raises(ValueError):
            e.call(apply)
        assert 'apply' not in e.events
        return
    if reason == 'tls':
        e.fail = 'tls'
    result = e.call(apply)
    if reason == 'timeout':
        monkeypatch.setattr(host.time, 'time', lambda: result['deadline'])
        access.poll()
    assert e.call(apply)['status'] == 'restored' and e.events.count('restore') == 1
    assert not routes(e)['routes'] and set(e.hostnames) == {data['hostname']}


def test_create_two_routes_from_one_template_and_manage_independently(creator, monkeypatch):
    e = creator
    listing = request('provider')
    del listing['profile']
    templates = e.call(dict(listing, action='host_route_templates', service=None))['routes']
    assert len(templates) == 1 and templates[0]['suffix'] == 'apps.example.test'
    assert {p['id'] for p in templates[0]['profiles']} == {'green', 'orange'}
    assert not routes(e)['routes'] and not e.events
    for name in ('north', 'south'):
        data = new_route(name)
        plan = e.call(data)
        assert plan['hostname'] == name + '.apps.example.test' and plan['previous'] == 'blue'
        apply = dict(data, action='host_apply', plan_id=plan['plan_id'])
        with pytest.raises(FileNotFoundError):
            e.call(dict(apply, service='other'))
        with pytest.raises(ValueError):
            e.call(dict(apply, template='other'))
        pending = e.call(apply)
        assert pending['status'] == 'pending' and e.call(apply) == pending
        assert all(r['service'] != name for r in routes(e)['routes'])
        with pytest.raises(ValueError):
            e.call(dict(apply, action='host_confirm', template='other'))
        assert e.call(dict(apply, action='host_confirm'))['status'] == 'applied'
        assert e.call(dict(listing, service=name, operation='route_create', action='host_receipt',
                           request_id=plan['request_id']))['status'] == 'applied'
        with pytest.raises(ValueError):
            e.call(new_route(name))
    monkeypatch.setattr(access, '_generation', 'new-helper')
    assert [r['hostname'] for r in routes(e)['routes']] == ['north.apps.example.test', 'south.apps.example.test']
    assert routes(e, 'north')['observer_ready']
    change_one = dict(request('route_change', 'orange'), service='north')
    plan = e.call(change_one)
    assert plan['hostname'] == 'north.apps.example.test'
    pending = e.call(dict(change_one, action='host_apply', plan_id=plan['plan_id']))
    assert pending['status'] == 'pending'
    assert routes(e, 'north')['profile'] == 'orange' and routes(e, 'south')['profile'] == 'green'
    monkeypatch.setattr(host.time, 'time', lambda: pending['deadline'])
    access.poll()
    assert routes(e, 'north')['profile'] == 'green' and e.events.count('apply') == 3


@pytest.mark.parametrize('fault', ['expired', 'restart', 'tls', 'lost', 'missing', 'revoked', 'index'])
def test_failed_creation_never_publishes_and_recovers(creator, monkeypatch, fault):
    e = creator
    data = new_route()
    plan = e.call(data)
    apply = dict(data, action='host_apply', plan_id=plan['plan_id'])
    if fault == 'missing':
        e.fail = 'missing'
        with pytest.raises(OSError):
            e.call(apply)
        assert not e.marker.exists() and 'apply' not in e.events
        return
    if fault in ('tls', 'lost'):
        e.fail = fault
    result = e.call(apply)
    if fault == 'index':
        def fail_index(*args):
            raise OSError('storage unavailable')
        monkeypatch.setattr(host, 'register_route', fail_index)
        assert e.call(dict(apply, action='host_confirm'))['status'] == 'restored'
    if fault == 'expired':
        monkeypatch.setattr(host.time, 'time', lambda: result['deadline'])
    if fault == 'restart':
        monkeypatch.setattr(access, '_generation', 'new-process')
    if fault == 'revoked':
        with sqlite3.connect(e.db) as db:
            db.execute("UPDATE application_extension_installations SET authority_epoch='next'")
        with pytest.raises(ValueError):
            e.call(dict(apply, action='host_confirm'))
        monkeypatch.setattr(host.time, 'time', lambda: result['deadline'])
    access.poll()
    assert e.call(apply)['status'] == 'restored'
    assert e.states['north']['digest'] == e.profiles['blue'] and not routes(e)['routes']
    assert e.events.count('apply') == e.events.count('restore') == 1


@pytest.mark.parametrize('fault', ['no-grant', 'taken', 'alias', 'wildcard', 'endpoint', 'absent', 'raw', 'drift'])
def test_creation_refusals(creator, fault):
    e = creator
    data = new_route()
    if fault == 'no-grant':
        e.manifest['allow']['org.example.test'].remove('route_create')
        publish(e)
    if fault == 'taken':
        e.states['north'] = dict(e.view, digest=e.profiles['orange'])
    if fault == 'alias':
        data['service'] = 'sample'
    if fault == 'wildcard':
        e.manifest['route_suffix'] = '*.example.test'
        publish(e)
    if fault == 'endpoint':
        data['service'] = 'elsewhere.test:1234'
    if fault == 'absent':
        data['profile'] = 'blue'
    if fault == 'raw':
        data['config'] = 'forbidden'
    if fault == 'drift':
        plan = e.call(data)
        data.update(action='host_apply', plan_id=plan['plan_id'])
        e.manifest['route_suffix'] = 'other.example.test'
        publish(e)
    with pytest.raises(ValueError):
        e.call(data)
    assert not e.marker.exists() and 'apply' not in e.events


@pytest.mark.skipif(not hasattr(os, 'memfd_create') or getattr(os, 'geteuid', lambda: 0)() == 0,
                    reason='Dedicated unprivileged Linux socket peer')
def test_slow_route_observer_can_finish_proof(creator, monkeypatch, tmp_path):
    monkeypatch.setattr(access, 'RUN', tmp_path)
    monkeypatch.setattr(access, '_exchange', _socket_exchange)
    route = dict(service='north', template='sample', hostname='north.apps.example.test', intent='route_change')
    guard = dict(creator.manifest['guard'], adapter_uid=os.geteuid()+1, observer_uid=os.geteuid())
    manifest = dict(creator.manifest, guard=guard, _route=route)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as server:
        server.bind(str(tmp_path / 'sample.observer'))
        server.listen(1)
        server.settimeout(4)

        def delayed_proof():
            conn, _ = server.accept()
            with conn:
                body = json.loads(conn.recv(4096))
                threading.Event().wait(2.2)
                conn.sendall(host._json(dict(nonce=body['nonce'], request_id=body['request_id'],
                    route=route, digest=body['digest'], revision=body['revision'], independent=True,
                    management=True, allowed=True, denied=True, tls=True)))

        worker = threading.Thread(target=delayed_proof, daemon=True)
        worker.start()
        access._proof('north', manifest, 'a'*32, 'b'*64, 'c'*64)
        worker.join(4)
        assert not worker.is_alive()


@pytest.mark.skipif(not hasattr(os, 'memfd_create') or getattr(os, 'geteuid', lambda: 0)() == 0,
                    reason='Dedicated unprivileged Linux socket peer')
def test_route_peer_requires_exact_host_and_intent_on_the_template_socket(creator, monkeypatch, tmp_path):
    e = creator
    run = tmp_path / 'peers'
    run.mkdir()
    monkeypatch.setattr(access, 'RUN', run)
    route = dict(service='north', template='sample', hostname='north.apps.example.test', intent='route_create')
    guard = dict(e.manifest['guard'], adapter_uid=os.geteuid(), observer_uid=os.geteuid()+1)
    manifest = dict(e.manifest, guard=guard, _route=route)
    seen = []
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as server:
        server.bind(str(run / 'sample.adapter'))
        server.listen(3)
        server.settimeout(4)

        def replies():
            for echo in (route, dict(route, hostname='other.apps.example.test'), None):
                conn, _ = server.accept()
                with conn:
                    raw, ancillary, *_ = conn.recvmsg(4096, socket.CMSG_SPACE(4))
                    fds = array.array('i')
                    fds.frombytes(ancillary[0][2])
                    with os.fdopen(fds[0], 'rb') as stream:
                        assert stream.read() == b'test-secret' and b'test-secret' not in raw
                    body = json.loads(raw)
                    seen.append((body['service'], body['route']))
                    conn.sendall(host._json(dict(e.view, nonce=body['nonce'], request_id=body['request_id'], route=echo)))

        worker = threading.Thread(target=replies, daemon=True)
        worker.start()
        assert _socket_exchange('north', manifest, 'adapter', dict(method='inspect', request_id='a'*32)) == e.view
        for _ in range(2):
            with pytest.raises(ValueError):
                _socket_exchange('north', manifest, 'adapter', dict(method='inspect', request_id='b'*32))
        worker.join(4)
        assert seen == [('sample', route)]*3


@pytest.mark.skipif(not hasattr(os, 'memfd_create') or getattr(os, 'geteuid', lambda: 0)() == 0,
                    reason='Dedicated unprivileged Linux socket peer')
def test_real_credential_descriptor_and_nonce(provider, monkeypatch, tmp_path):
    e = provider
    run = tmp_path / 'run'
    run.mkdir()
    monkeypatch.setattr(access, 'RUN', run)
    e.manifest['guard'] = dict(operation='tunnel_connect', target='lab', observer_uid=os.geteuid()+1,
                               adapter_uid=os.geteuid())
    e.manifest['security'] = dict(dns_name=None, port=None, token=True)
    publish(e)
    perform(e, 'install')
    security.stage_token('sample', b'dummy-value')
    perform(e, 'token_activate')
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as server:
        server.bind(str(run / 'sample.adapter'))
        server.listen(2)
        server.settimeout(4)
        checks = []

        def accept():
            for wrong in (False, True):
                conn, _ = server.accept()
                with conn:
                    raw, ancillary, *_ = conn.recvmsg(4096, socket.CMSG_SPACE(4))
                    assert b'dummy-value' not in raw
                    fds = array.array('i')
                    fds.frombytes(ancillary[0][2])
                    with os.fdopen(fds[0], 'rb') as stream:
                        assert stream.read() == b'dummy-value'
                        with pytest.raises(OSError):
                            os.write(stream.fileno(), b'x')
                    body = json.loads(raw)
                    reply = dict(request_id=body['request_id'], nonce='bad' if wrong else body['nonce'],
                                 outcome='original', digest=e.manifest['profiles']['blue'], ready=True, revision='a'*64)
                    conn.sendall(host._json(reply))
                    checks.append(True)

        worker = threading.Thread(target=accept, daemon=True)
        worker.start()
        assert access._remote('sample', e.manifest, 'b'*32)['ready']
        with pytest.raises(ValueError):
            access._remote('sample', e.manifest, 'b'*32)
        worker.join(4)
        assert checks == [True, True]
        e.manifest['guard']['adapter_uid'] += 2
        with pytest.raises(ValueError):
            access._remote('sample', e.manifest, 'b'*32)
        conn, _ = server.accept()
        with conn:
            assert not conn.recv(32)
