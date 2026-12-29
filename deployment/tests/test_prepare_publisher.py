"""Linux-only offline publisher preparation; no system services or remote access."""
import shutil
import subprocess
import sys

import pytest

from components.system_runtime.tests.test_managed_access import (
    access, guarded, host, provider, publication, request,
)
from deployment import prepare_publisher as kit

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux publisher staging')


@pytest.fixture
def spec():
    return dict(name='sample', module='org.example.test', version='1.2.3', target='isolated',
                adapter_uid=1101, observer_uid=1102, edge_uid=1103, socket_group='edge_test',
                domains=[dict(domain='example.org', apex=True, subdomains=True)],
                profiles={'blue': dict(socket='/run/example/blue.sock', health=host._sha(b'blue'))},
                slots=2, management_host='admin.example.net',
                pins=dict(adapter=host._sha(b'portable program'), adapter_unit=host._sha(b'neutral unit'),
                          observer=host._sha(b'observe'), observer_unit=host._sha(b'probe unit')))


def test_order_independent_rerun(spec, tmp_path):
    spec['profiles']['amber'] = dict(socket='/run/example/amber.sock', health=host._sha(b'amber'))
    first = kit.prepare(spec, tmp_path / 'first')
    spec['profiles'] = dict(reversed(list(spec['profiles'].items())))
    assert kit.prepare(spec, tmp_path / 'first') == first == kit.prepare(spec, tmp_path / 'second')


def test_optional_network_delegation(spec, tmp_path):
    base = tmp_path / 'out'
    local = dict(kind='local', port=9100)
    lan = dict(kind='lan', ip='192.168.10.12', port=80)
    spec['network_access'] = dict(networks=['192.168.10.0/24'], endpoints=[local, lan])
    kit.prepare(spec, base)
    unit = (base / 'listener.service').read_bytes()
    assert b'192.168.10.12/32' in unit and b'127.0.0.1/32' in unit and b'/24' not in unit
    assert 'destination_policy' in kit.read_json(base / 'catalog/provider.json')['allow'][spec['module']]
    path = base / kit.NETWORK
    state = kit.read_json(path)
    assert state['enabled'] == []
    path.write_bytes(host._json(dict(state, enabled=[local], revision=1)))
    digest = kit.prepare(spec, base)
    backup = tmp_path / 'backup'
    assert kit.copy_verified(spec, base, backup) == digest
    assert kit.copy_verified(spec, backup, tmp_path / 'restored', digest) == digest
    assert kit.read_json(tmp_path / 'restored' / kit.NETWORK)['enabled'] == [local]
    path.write_bytes(host._json(dict(state, enabled=[dict(lan, ip='192.168.10.13')], revision=1)))
    with pytest.raises(ValueError):
        kit.prepare(spec, base)
    path.unlink()
    with pytest.raises((OSError, ValueError)):
        kit.prepare(spec, base)


def test_upgrade_cli_preserves_existing_policy(spec, tmp_path):
    local = dict(kind='local', port=9100)
    spec['network_access'] = dict(networks=[], endpoints=[local])
    base, out = tmp_path / 'base', tmp_path / 'out'
    kit.prepare(spec, base)
    state = kit.read_json(base / kit.NETWORK)
    (base / kit.NETWORK).write_bytes(host._json(dict(state, enabled=[local], revision=3)))
    digest = kit.fingerprint(kit.snapshot(base, spec))
    updated = dict(spec, lifecycle=True)
    config = tmp_path / 'next.json'
    config.write_bytes(host._json(updated))
    result = subprocess.check_output([sys.executable, '-B', '-m', 'deployment.prepare_publisher',
                                      config, 'upgrade', base, out, '--sha256', digest], text=True)
    assert result.strip() == kit.fingerprint(kit.snapshot(out, updated))
    assert (out / kit.NETWORK).read_bytes() == (base / kit.NETWORK).read_bytes()
    assert kit.fingerprint(kit.snapshot(base, spec)) == digest


def test_upgrade_refuses_drift_and_overwrite(spec, tmp_path):
    base, out = tmp_path / 'base', tmp_path / 'out'
    digest = kit.prepare(spec, base)
    updated = dict(spec, lifecycle=True)
    for changed in (spec, dict(updated, slots=3), dict(updated, module='org.other.example'),
                    dict(updated, network_access=dict(networks=[], endpoints=[dict(kind='local', port=8887)]))):
        with pytest.raises(ValueError):
            kit.upgrade(changed, base, out, digest)
    with pytest.raises(ValueError, match='fingerprint'):
        kit.upgrade(updated, base, out, '0'*64)
    with pytest.raises(ValueError, match='nested'):
        kit.upgrade(updated, base, base / 'child', digest)
    assert not out.exists()
    out.mkdir()
    with pytest.raises(ValueError, match='already exists'):
        kit.upgrade(updated, base, out, digest)
    assert not list(out.iterdir())
    assert kit.fingerprint(kit.snapshot(base, spec)) == digest


def test_cli_and_checker(spec, tmp_path):
    source, base = tmp_path / 'input.json', tmp_path / 'out'
    source.write_bytes(host._json(spec))
    args = [sys.executable, '-B', '-m', 'deployment.prepare_publisher', str(source)]
    digest = subprocess.check_output([*args, 'prepare', base])
    assert digest == subprocess.check_output([*args, 'verify', base])
    catalog = base / 'catalog'
    checker = catalog / 'check'
    slot = kit.read_json(catalog / 'provider.json')['origins']['auto-1']
    for data in ((catalog / 'blue.conf').read_bytes(), host._json(slot)):
        subprocess.run([checker], input=data, check=True)
    assert subprocess.run([checker], input=b'{}').returncode != 0
    assert b'PrivateNetwork=true' in (base / 'listener.service').read_bytes()


@pytest.mark.parametrize('bad', [
    {'name': '../escape'}, {'slots': 31}, {'token': 'unexpected'}, {'edge_uid': 1102},
    {'observer_uid': 1101}, {'management_host': 'admin.example.org'}, {'socket_group': 'root'},
    {'profiles': {'blue': {'socket': 'http://localhost', 'health': '0'*64}}},
])
def test_refuse_before_writing(spec, bad, tmp_path):
    with pytest.raises(ValueError):
        kit.prepare(dict(spec, **bad), tmp_path / 'out')
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('problem', ['missing', 'symlink', 'conflict', 'foreign', 'pending', 'tamper'])
def test_never_repair_in_place(spec, tmp_path, problem):
    base = tmp_path / 'out'
    kit.prepare(spec, base)
    path = base / kit.BINDINGS
    if problem in ('missing', 'symlink'):
        path.unlink()
        if problem == 'symlink':
            path.symlink_to(base / kit.INDEX)
    elif problem == 'conflict':
        spec['slots'] = 3
    elif problem == 'foreign':
        (base / 'routes/hosts/other.example.net').symlink_to('/tmp')
    elif problem == 'pending':
        (base / 'journal/.guard').touch()
    else:
        (base / 'edge.locations').write_bytes(b'changed')
    with pytest.raises((ValueError, OSError)):
        kit.prepare(spec, base)
    with pytest.raises((ValueError, OSError)):
        kit.copy_verified(spec, base, tmp_path / 'backup')
    assert not (tmp_path / 'backup').exists()
    if problem == 'missing':
        assert not path.exists()


@pytest.mark.parametrize('lifecycle', [False, True])
def test_preserve_confirmed_name_and_registration(tmp_path, spec, guarded, monkeypatch, lifecycle):
    e = guarded
    if lifecycle:
        local = dict(kind='local', port=9100)
        lan = dict(kind='lan', ip='192.168.10.12', port=80)
        spec.update(slots=3, lifecycle=True, network_access=dict(networks=['192.168.10.0/24'], endpoints=[local, lan]))
    base = tmp_path / 'first'
    kit.prepare(spec, base)
    for path in (base / 'catalog').iterdir():
        shutil.copy(path, e.source / path.name)
    (e.dest / 'current.conf').write_bytes((e.source / 'absent.conf').read_bytes())
    bank = host.STATE / '.destinations' / 'sample'
    bank.mkdir(parents=True, mode=0o750)
    shutil.copy(base / kit.BINDINGS, bank / 'bindings.json')
    if lifecycle:
        shutil.copy(base / kit.NETWORK, bank / 'network.json')
        shutil.copy(base / kit.INDEX, host.STATE / '.journal' / '.created-routes')
    manifest = kit.read_json(e.source / 'provider.json')
    adapter = kit.publisher.Adapter(base / 'routes', 'sample', manifest, host._sha(b'test-secret'))
    def fetch(address, path):
        if path == '/.3mm-route-denied' or adapter.state(address)[0] == adapter.absent:
            return 404, b''
        for key, row in manifest['origins'].items():
            if host._sha(host._json(row)) == adapter.state(address)[0]:
                return 200, kit.pool.health('sample', key)
        return 200, b'blue'

    witness = kit.publisher.Observer(base / 'routes', 'sample', manifest, fetch, lambda: True,
                                     kit.read_json(base / 'observer.json')['fingerprints'])

    def exchange(name, manifest, role, payload):
        packet = dict(payload, service='sample', target=spec['target'], operation='route_change',
                      version=spec['version'], route=manifest['_route'])
        return adapter.handle(packet, b'test-secret') if role == 'adapter' else witness.handle(packet)

    monkeypatch.setattr(access, '_exchange', exchange)
    data = request('destination_define')
    data.pop('profile')
    data.update(action='host_destination_preview', origin='auto-1', destination='shop',
                source=dict(kind='application', module=spec['module'], package=5, path='/public'))
    plan = host.handle(data, e.db)
    assert host.handle(dict(data, action='host_destination_approve', plan_id=plan['plan_id']), e.db)['status'] == 'added'
    route = dict(publication(), profile='shop')
    plan = host.handle(route, e.db)
    apply = dict(route, action='host_apply', plan_id=plan['plan_id'])
    assert host.handle(apply, e.db)['status'] == 'pending'
    assert host.handle(dict(apply, action='host_confirm'), e.db)['status'] == 'applied'
    if lifecycle:
        def decide(operation, **fields):
            preview = request(operation)
            preview.pop('profile')
            preview.update(action='host_destination_preview', **fields)
            plan = host.handle(preview, e.db)
            return host.handle(dict(preview, action='host_destination_approve', plan_id=plan['plan_id']), e.db)

        def switch(profile, recovery=None):
            change = dict(request('route_change', profile), service='front')
            preview = host.handle(change, e.db)
            apply = dict(change, action='host_apply', plan_id=preview['plan_id'])
            assert host.handle(apply, e.db)['status'] == 'pending'
            if recovery:
                with monkeypatch.context() as patch:
                    if recovery == 'restart':
                        patch.setattr(access, '_generation', 'new')
                    else:
                        later = access.time.time() + 100
                        patch.setattr(access.time, 'time', lambda: later)
                    access.poll()
                assert host.handle(apply, e.db)['status'] == 'restored'
            else:
                assert host.handle(dict(apply, action='host_confirm'), e.db)['status'] == 'applied'

        for slot, target, alias in [('auto-2', local, 'clock'), ('auto-3', lan, 'screen')]:
            assert decide('destination_policy', source=target, enabled=True)['status'] == 'applied'
            assert decide('destination_define', origin=slot, destination=alias, source=target)['status'] == 'added'
        with pytest.raises(ValueError):
            decide('destination_retire', destination='shop')
        switch('clock')
        with pytest.raises(ValueError):
            decide('destination_retire', destination='clock')
        switch('screen')
        with monkeypatch.context() as patch:
            patch.setattr(witness, 'management', lambda: False)
            with pytest.raises(ValueError):
                decide('destination_retire', destination='clock')
        assert not kit.pool.retired(kit.pool.bindings('sample')['clock'])
        screen = adapter.state('example.org')[0]
        for recovery in ('restart', 'timeout'):
            switch('absent', recovery)
            assert adapter.state('example.org')[0] == screen
        switch('absent')
        assert fetch('example.org', '/')[0] == 404
        assert 'front' in host._created()
        switch('shop')
        switch('absent')
        assert decide('destination_retire', destination='shop')['status'] == 'retired'
        with pytest.raises(ValueError):
            switch('shop')
        assert kit.pool.available(manifest, kit.pool.bindings('sample')) is None
        shutil.copy(bank / 'network.json', base / kit.NETWORK)
    shutil.copy(bank / 'bindings.json', base / kit.BINDINGS)
    for name in ('.created-routes', route['request_id']):
        shutil.copy(host.STATE / '.journal' / name, base / 'journal' / name)

    inode = (base / kit.BINDINGS).stat().st_ino
    digest = kit.prepare(spec, base)
    assert (base / kit.BINDINGS).stat().st_ino == inode
    backup, restored = tmp_path / 'backup', tmp_path / 'restored'
    assert kit.copy_verified(spec, base, backup) == digest
    with pytest.raises(ValueError):
        kit.copy_verified(spec, backup, restored, '0'*64)
    assert kit.copy_verified(spec, backup, restored, digest) == digest
    assert kit.read_json(restored / kit.BINDINGS)['shop']['origin'] == 'auto-1'
    assert kit.pool.retired(kit.read_json(restored / kit.BINDINGS)['shop']) == lifecycle
    assert kit.publisher.Table(restored / 'routes', 'sample', manifest).state('example.org') == adapter.state('example.org')
    if not lifecycle:
        updated = dict(spec, lifecycle=True, network_access=dict(
            networks=[], endpoints=[dict(kind='local', port=9100)]))
        out = tmp_path / 'upgraded'
        upgraded = kit.upgrade(updated, backup, out, digest)
        assert kit.fingerprint(kit.snapshot(out, updated)) == upgraded
        assert kit.fingerprint(kit.snapshot(backup, spec)) == digest
        assert kit.read_json(out / kit.NETWORK)['enabled'] == []
        new_manifest = kit.read_json(out / 'catalog/provider.json')
        assert kit.publisher.Table(out / 'routes', 'sample', new_manifest).state('example.org') == adapter.state('example.org')
        for key in (kit.BINDINGS, kit.INDEX, 'journal/' + route['request_id'], 'edge.locations'):
            assert (out / key).read_bytes() == (backup / key).read_bytes()
        with pytest.raises(ValueError):
            kit.upgrade(dict(updated, network_access=dict(
                networks=[], endpoints=[dict(kind='local', port=9101)])), out, tmp_path / 'rebound', upgraded)
    with pytest.raises(ValueError):
        kit.copy_verified(spec, backup, base, digest)
    for path in (backup / 'journal' / route['request_id'], backup / 'routes/history' / route['request_id']):
        original = path.read_bytes()
        path.unlink()
        with pytest.raises((ValueError, OSError, KeyError)):
            kit.prepare(spec, backup)
        path.write_bytes(original)
    bindings = kit.read_json(backup / kit.BINDINGS)
    bindings['shop']['source']['path'] = '/different'
    (backup / kit.BINDINGS).write_bytes(host._json(bindings))
    with pytest.raises(ValueError, match='reassigned'):
        kit.prepare(spec, backup)
    (backup / kit.BINDINGS).write_bytes(b'{}')
    with pytest.raises(ValueError):
        kit.prepare(spec, backup)
