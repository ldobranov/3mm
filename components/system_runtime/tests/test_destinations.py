"""Registration is a local decision, never an implicit public route."""
import os
import sqlite3

import pytest

from components.system_runtime import destinations as dst, route_publisher as pub
from components.system_runtime import destination_pool as bank
from components.system_runtime.tests.test_managed_access import (
    creator, guarded, host, provider, publication, publisher, publish, request,
)

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local filesystem and locks')


@pytest.fixture
def pool(publisher):
    e = publisher
    e.manifest['allow']['org.example.test'].append('destination_add')
    e.manifest['origins'] = {
        'app': dict(kind='application', module='org.example.test', package=5,
                    socket='/run/demo/app.sock', health='1'*64),
        'local': dict(kind='local', ip='127.0.0.1', port=9001, health='2'*64),
        'device': dict(kind='lan', ip='192.168.10.11', port=80, health='3'*64)}
    publish(e)
    e.query = request('destination_add')
    e.query.pop('profile')
    e.query.update(action='host_destinations')
    return e


def preview(e, key='app', alias='shop'):
    data = dict(e.query, action='host_destination_preview', origin=key, destination=alias)
    plan = e.call(data)
    return dict(data, action='host_destination_approve', plan_id=plan['plan_id'])


@pytest.fixture
def automatic(pool):
    e = pool
    policy = dict(count=2, applications=True, local_ports=[9100], lan_ports=[80], networks=['192.168.10.0/24'])
    e.manifest['automatic'] = policy
    e.manifest['origins'].update(bank.slots('sample', policy))
    e.manifest['allow']['org.example.test'].append('destination_define')
    (host.STATE / '.destinations' / 'sample').mkdir(mode=0o750, parents=True)
    bank.file('sample').write_text('{}')
    e.options = dict(e.query, operation='destination_define')
    publish(e)
    return e


@pytest.mark.parametrize('source', [
    dict(kind='application', module='org.example.test', package=5, path='/public'),
    dict(kind='local', port=9100), dict(kind='lan', ip='192.168.10.7', port=80)])
def test_define_immutable_source(automatic, source):
    e = automatic
    opts = e.call(e.options)
    assert dst.valid_response(e.options, opts) and opts['slot'] == 'auto-1'
    assert len(e.call(e.query)['origins']) == 3
    with pytest.raises(ValueError):
        preview(e, opts['slot'])
    data = dict(e.options, action='host_destination_preview', source=source, origin=opts['slot'], destination='shop')
    plan = e.call(data)
    approve = dict(data, action='host_destination_approve', plan_id=plan['plan_id'])
    with pytest.raises(ValueError):
        e.call(dict(approve, source=dict(kind='lan', ip='192.168.10.8', port=80)))
    assert e.call(approve)['status'] == 'added'
    assert e.call(e.options)['slot'] == 'auto-2'
    assert {'origin': opts['slot'], 'destination': 'shop', 'kind': source['kind']} in e.call(e.query)['origins']
    assert not e.calls and not e.events
    with pytest.raises(ValueError):
        e.call(approve)
    with pytest.raises(ValueError):
        e.call(dict(data, origin='auto-2', destination='other'))
    assert e.call(preview(e, 'app', 'legacy'))['status'] == 'added'
    assert set(host._manifest('sample')['profiles']) >= {'legacy', 'shop'}
    route = dict(publication(), profile='shop')
    plan = e.call(route)
    assert plan['config_sha256'] == host._sha(host._json(e.manifest['origins']['auto-1']))
    apply = dict(route, action='host_apply', plan_id=plan['plan_id'])
    assert e.call(apply)['status'] == 'pending'
    assert e.call(dict(apply, action='host_confirm'))['status'] == 'applied'


@pytest.mark.parametrize('bad', [
    dict(kind='application', module='org.example.test', package=6, path='/shop'),
    dict(kind='application', module='org.example.test', package=5, path='/../admin'),
    dict(kind='local', port=8080), dict(kind='local', port=9101), dict(kind='local', port=True),
    dict(kind='lan', ip='127.0.0.1', port=80), dict(kind='lan', ip='192.168.20.2', port=80),
    dict(kind='lan', ip='192.168.10.255', port=80), dict(kind='lan', ip='192.168.10.2', port=22)])
def test_automatic_rejects_non_delegated_target(automatic, bad):
    e = automatic
    with pytest.raises(ValueError):
        e.call(dict(e.options, action='host_destination_preview', source=bad, origin='auto-1', destination='shop'))
    assert not bank.bindings('sample')


@pytest.fixture
def managed(automatic):
    e = automatic
    e.local = dict(kind='local', port=9100)
    e.lan = dict(kind='lan', ip='192.168.10.12', port=80)
    policy = e.manifest['automatic']
    policy['endpoints'] = [e.local, e.lan]
    e.manifest['origins'] = bank.slots('sample', policy)
    e.manifest['allow']['org.example.test'].append('destination_policy')
    publish(e)
    e.path = bank.file('sample').with_name('network.json')
    e.path.write_bytes(host._json(dst.network.initial('sample', policy)))
    e.access = dict(e.options, operation='destination_policy')
    e.enable = dict(e.access, action='host_destination_preview', source=e.local, enabled=True)
    return e


def decision(e, data):
    plan = e.call(data)
    assert dst.valid_response(data, plan)
    return dict(data, action='host_destination_approve', plan_id=plan['plan_id'])


def test_access_exact_and_revocable_without_reassignment(managed):
    e = managed
    assert dst.valid_response(e.access, e.call(e.access))
    assert e.call(e.options)['local_ports'] == e.call(e.options)['lan_targets'] == []
    register = dict(e.options, action='host_destination_preview', source=e.local,
                    origin='auto-1', destination='shop')
    with pytest.raises(ValueError):
        e.call(register)
    with pytest.raises(ValueError):
        e.call(dict(e.enable, source=dict(e.lan, ip='192.168.10.13')))
    approval = decision(e, e.enable)
    assert dst.valid_response(approval, e.call(approval))
    with pytest.raises(ValueError):
        e.call(approval)
    assert e.call(e.options)['local_ports'] == [9100]
    e.call(decision(e, register))
    assert e.call(e.access)['entries'][0]['destination'] == 'shop'
    route = dict(publication(), profile='shop')
    assert e.call(route)['plan_id']
    e.call(decision(e, dict(e.enable, enabled=False)))
    with pytest.raises(ValueError):
        e.call(route)
    assert bank.bindings('sample')['shop']['source'] == e.local
    e.call(decision(e, dict(e.enable, source=e.lan)))
    opts = e.call(e.options)
    assert dst.valid_response(e.options, opts) and opts['lan_targets'] == [e.lan]
    assert opts['local_ports'] == [] and opts['slot'] == 'auto-2'
    assert set(e.events) <= {'inspect', 'probe'} and not host._created()


@pytest.mark.parametrize('bad', ['grant', 'session', 'timeout', 'changed', 'replaced', 'corrupt', 'missing'])
def test_policy_denied(managed, bad, monkeypatch):
    e = managed
    approve = decision(e, e.enable)
    if bad == 'grant':
        e.manifest['allow']['org.example.test'].remove('destination_policy')
        publish(e)
    elif bad == 'session':
        with sqlite3.connect(e.db) as db:
            db.execute('UPDATE sessions SET is_active=0')
    elif bad == 'timeout':
        future = dst.time.time() + 121
        monkeypatch.setattr(dst.time, 'time', lambda: future)
    elif bad == 'changed':
        approve['source'] = e.lan
    elif bad == 'replaced':
        e.call(e.enable)
    elif bad == 'corrupt':
        e.path.write_bytes(b'{}')
    else:
        e.path.unlink()
    before = e.path.read_bytes() if e.path.exists() else None
    with pytest.raises((ValueError, FileNotFoundError)):
        e.call(approve)
    assert (e.path.read_bytes() if e.path.exists() else None) == before


def test_policy_is_not_registration_or_implicit_delegation(automatic):
    e = automatic
    with pytest.raises(ValueError):
        e.call(dict(e.options, operation='destination_policy'))


def test_policy_change_invalidates_unfinished_registration(managed):
    e = managed
    e.call(decision(e, e.enable))
    data = dict(e.options, action='host_destination_preview', source=e.local,
                origin='auto-1', destination='shop')
    stale = decision(e, data)
    e.call(decision(e, dict(e.enable, enabled=False)))
    e.call(decision(e, e.enable))
    with pytest.raises(ValueError):
        e.call(stale)
    assert not bank.bindings('sample')


@pytest.fixture
def retireable(managed):
    e = managed
    e.manifest['allow']['org.example.test'].append('destination_retire')
    e.profiles['absent'] = e.profiles.pop('blue')
    e.manifest['default'] = 'absent'
    (e.source / 'blue.conf').rename(e.source / 'absent.conf')
    publish(e)
    e.index = host.STATE / '.journal' / '.created-routes'
    e.index.write_text('{}')
    e.app = dict(kind='application', module='org.example.test', package=5, path='/public')
    e.register = dict(e.options, action='host_destination_preview', source=e.app,
                      origin='auto-1', destination='shop')
    e.call(decision(e, e.register))
    e.listing = dict(e.options, operation='destination_retire')
    e.retire = dict(e.listing, action='host_destination_preview', destination='shop')
    return e


def test_revoked_endpoint_blocks_new_routes_but_can_be_retired(retireable):
    e = retireable
    e.call(decision(e, e.enable))
    data = dict(e.register, origin='auto-2', destination='clock', source=e.local)
    e.call(decision(e, data))
    retire = dict(e.retire, destination='clock')
    stale = decision(e, retire)
    e.call(decision(e, dict(e.enable, enabled=False)))
    assert {r['destination']: r['state'] for r in e.call(e.listing)['entries']}['clock'] == 'blocked'
    with pytest.raises(ValueError):
        e.call(stale)
    assert e.call(decision(e, retire))['status'] == 'retired'
    e.call(decision(e, e.enable))
    assert e.call(e.options)['slot'] is None
    assert {r['destination']: r['state'] for r in e.call(e.listing)['entries']}['clock'] == 'retired'


def test_changed_package_and_permanent_retirement(retireable):
    e = retireable
    assert e.call(e.listing)['entries'][0]['state'] == 'available'
    stale = decision(e, e.retire)
    with sqlite3.connect(e.db) as db:
        db.execute('UPDATE application_extension_installations SET module_package_id=10')
    assert e.call(e.listing)['entries'][0]['state'] == 'blocked'
    with pytest.raises(ValueError):
        e.call(stale)
    approve = decision(e, e.retire)
    assert e.call(approve)['status'] == 'retired'
    assert e.call(e.listing)['entries'][0]['state'] == 'retired'
    assert not e.call(e.query)['origins']
    assert e.call(e.options)['slot'] == 'auto-2'
    with pytest.raises(ValueError):
        e.call(approve)
    with pytest.raises(ValueError):
        e.call(dict(e.register, origin='auto-2', source=dict(e.app, package=10)))
    assert e.call(dict(e.register, origin='auto-2', destination='new-shop', source=dict(e.app, package=10)))['plan_id']
    with sqlite3.connect(e.db) as db:
        db.execute('UPDATE application_extension_installations SET module_package_id=5')
    with pytest.raises(ValueError):
        e.call(dict(e.register, origin='auto-2', destination='again'))
    assert not e.events


@pytest.mark.parametrize('bad', ['grant', 'session', 'timeout', 'pending', 'missing', 'changed'])
def test_retirement_refuses_unproven_state(retireable, bad, monkeypatch):
    e = retireable
    approval = decision(e, e.retire)
    if bad == 'grant':
        e.manifest['allow']['org.example.test'].remove('destination_retire')
        publish(e)
    elif bad == 'session':
        with sqlite3.connect(e.db) as db:
            db.execute('UPDATE sessions SET is_active=0')
    elif bad == 'timeout':
        later = dst.time.time() + 121
        monkeypatch.setattr(dst.time, 'time', lambda: later)
    elif bad == 'pending':
        e.marker.touch()
    elif bad == 'missing':
        e.index.unlink()
    else:
        approval['destination'] = 'other'
    with pytest.raises((ValueError, FileNotFoundError)):
        e.call(approval)
    assert 'retired' not in bank.bindings('sample')['shop']


def test_define_permission_revoked(automatic):
    e = automatic
    data = dict(e.options, action='host_destination_preview', source=dict(kind='local', port=9100),
                origin='auto-1', destination='shop')
    plan = e.call(data)
    e.manifest['allow']['org.example.test'].remove('destination_define')
    publish(e)
    with pytest.raises(ValueError):
        e.call(dict(data, action='host_destination_approve', plan_id=plan['plan_id']))
    assert not bank.bindings('sample')


def test_listener_unit_is_bound_to_operator_networks_only(automatic):
    policy = automatic.manifest['automatic']
    unit = bank.listener_unit('sample', policy, 1003, 'sample_sockets')
    assert b'IPAddressDeny=any' in unit and b'IPAddressAllow=192.168.10.0/24 127.0.0.1/32' in unit
    for bad in [dict(networks=['0.0.0.0/0']), dict(networks=['192.168.0.0/16']), dict(local_ports=[8080])]:
        with pytest.raises(ValueError):
            bank.listener_unit('sample', dict(policy, **bad), 1003, 'sample_sockets')


def test_missing_bank_cannot_reassign_live_selector(automatic):
    bank.file('sample').unlink()
    with pytest.raises(FileNotFoundError):
        automatic.call(automatic.options)


@pytest.mark.parametrize('key', ['app', 'local', 'device'])
def test_registration_and_publication_are_separate(pool, key):
    e = pool
    choices = e.call(e.query)['origins']
    assert [r['kind'] for r in choices] == ['application', 'lan', 'local']
    assert all(r['destination'] is None for r in choices)
    route = dict(publication(), profile='shop')
    approve = preview(e, key)
    with pytest.raises((KeyError, ValueError)):
        e.call(route)
    assert e.call(approve)['status'] == 'added'
    assert not e.calls and not e.events
    assert {r['origin']: r['destination'] for r in e.call(e.query)['origins']}[key] == 'shop'
    with pytest.raises(ValueError):
        e.call(approve)
    with pytest.raises(ValueError):
        preview(e, key, 'again')
    with pytest.raises(ValueError):
        preview(e, 'app', 'shop')
    plan = e.call(route)
    assert plan['config_sha256'] == host._sha(host._json(e.manifest['origins'][key]))
    apply = dict(route, action='host_apply', plan_id=plan['plan_id'])
    assert e.call(apply)['status'] == 'pending'
    with pytest.raises(ValueError):
        preview(e, 'device' if key != 'device' else 'app', 'other')
    assert e.call(dict(apply, action='host_confirm'))['status'] == 'applied'


@pytest.mark.parametrize('reason', ['authority', 'session', 'timeout', 'target', 'policy', 'binding', 'race', 'grant'])
def test_stale_or_changed_approval_denied(pool, monkeypatch, reason):
    e = pool
    approve = preview(e)
    if reason in ('authority', 'session'):
        with sqlite3.connect(e.db) as db:
            db.execute("UPDATE application_extension_installations SET authority_epoch='next'" if reason == 'authority'
                       else 'UPDATE sessions SET is_active=0')
    elif reason == 'timeout':
        now = dst.time.time()
        monkeypatch.setattr(dst.time, 'time', lambda: now + 121)
    elif reason == 'policy':
        e.manifest['origins']['app']['socket'] = '/run/other.sock'
        publish(e)
    elif reason == 'target':
        approve['origin'] = 'device'
    elif reason == 'binding':
        approve['binding'] = '9'*64
    elif reason == 'race':
        preview(e, 'local', 'other')
    else:
        e.manifest['allow']['org.example.test'].remove('destination_add')
        publish(e)
    with pytest.raises(ValueError):
        e.call(approve)
    assert not e.events and not dst.registry('sample')


def test_target_disabled_before_keep_restores_route(pool):
    e = pool
    with sqlite3.connect(e.db) as db:
        db.execute("INSERT INTO application_extension_installations VALUES('org.demo.target','target','managed','epoch','inc',5,1,'active')")
    e.manifest['origins']['app']['module'] = 'org.demo.target'
    publish(e)
    e.call(preview(e))
    data = dict(publication(), profile='shop')
    apply = dict(data, action='host_apply', plan_id=e.call(data)['plan_id'])
    assert e.call(apply)['status'] == 'pending'
    with sqlite3.connect(e.db) as db:
        db.execute("UPDATE application_extension_installations SET enabled=0 WHERE module_id='org.demo.target'")
    assert e.call(dict(apply, action='host_confirm'))['status'] == 'restored'
    assert not host._created()


def test_missing_package_and_untrusted_inputs(pool):
    e = pool
    with sqlite3.connect(e.db) as db:
        db.execute("UPDATE application_extension_installations SET module_package_id=10")
    assert len(e.call(e.query)['origins']) == 2
    with pytest.raises(ValueError):
        preview(e)
    for extra in ({'url': 'https://example.org'}, {'origin': '../app'}, {'destination': 'absent'},
                  {'destination': 'blue'}, {'destination': 'xn--test'}):
        data = dict(e.query, action='host_destination_preview', origin='app', destination='shop')
        with pytest.raises(ValueError):
            e.call(dict(data, **extra))
    assert not e.events


@pytest.mark.parametrize('ip', ['example.org', '169.254.169.254', '127.0.0.1', '0.0.0.0',
                                '192.168.1.255', '10.0.1.1:80', '::1', '8.8.8.8'])
def test_lan_requires_literal_private_target(ip):
    with pytest.raises(ValueError):
        dst.endpoints({'room': dict(kind='lan', ip=ip, port=80, health='2'*64)})


def test_render_dedicated_origins(pool):
    origins = pool.manifest['origins']
    fragment = pub.nginx_locations('/run/edge', {'start': '/run/start.sock'}, pool.manifest['route_domains'], origins)
    for target in ('unix:/run/demo/app.sock:', '127.0.0.1:9001', '192.168.10.11:80'):
        assert f'proxy_pass http://{target};' in fragment
    origins['local']['port'] = 8080
    with pytest.raises(ValueError):
        dst.endpoints(origins)
