import json
import os
from types import SimpleNamespace
import pytest
from components.system_runtime import domain_setup as setup, managed_services as host

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Linux services')


@pytest.fixture
def env(tmp_path):
    events = []
    class API:
        def __init__(self, token):
            assert token == 's'*30
        def check(self, zone, name):
            events.append('check')
            return dict(zone_id='a'*32, account='b'*32)
        def tunnel(self, *args):
            events.append('create')
            return 'test'
        def dns(self, *args):
            events.append('dns')
            return {'id': 'c'*32}
        def undo_dns(self, *args):
            events.append('undo_dns')
        def undo_tunnel(self, *args):
            events.append('undo_tunnel')
    class Peer:
        value = None
        def current(self):
            return self.value
        def prepare(self, account, tunnel, secret):
            self.value = dict(AccountTag=account, TunnelID=tunnel)
        def discard(self, tunnel):
            assert tunnel == self.value['TunnelID']
            self.value = None
    (tmp_path/'private').mkdir()
    (tmp_path/'proof').write_bytes(b'correct')
    setup.save(tmp_path/'active.json', [])
    b = setup.Broker(tmp_path, Peer(), ['admin.example.com'], API, lambda *args: (200, b'correct'))
    data = dict(step='preview', binding='a'*64, zone='example.com', hostname='new.example.com', token='s'*30)
    def start():
        plan = b.handle(data)
        assert plan['status'] == 'preview' and data['token'] not in str(plan)
        msg = dict(step='apply', binding=data['binding'], plan=plan['plan'], approved=True)
        assert b.handle(msg)['status'] == 'checking'
        assert data['token'] not in b.journal.read_text()
        return msg
    return SimpleNamespace(b=b, data=data, events=events, start=start)


def test_confirm_exact_domain_and_reuse_only_own_connector(env):
    b = env.b
    msg = env.start()
    assert not b.names()
    with pytest.raises(ValueError):
        b.handle(dict(msg, step='confirm'))
    b.tick()
    for change in (dict(binding='1'*64), dict(plan='2'*64), dict(approved=False)):
        with pytest.raises(ValueError):
            b.handle(dict(msg, step='confirm', **change))
    assert b.handle(dict(msg, step='confirm'))['domains'] == ['new.example.com']
    assert b.api is None
    with pytest.raises(ValueError):
        b.handle(msg)
    env.data['hostname'] = 'another.example.com'
    env.start()
    b.limit = 0
    b.tick()
    assert b.names() == ['new.example.com'] and env.events.count('create') == 1
    assert env.events[-1] == 'undo_dns'


def test_wrong_edge_expires_and_restores(env):
    env.b.fetch = lambda *a: (200, b'wrong')
    env.start()
    env.b.tick()
    assert env.b.state == 'checking'
    env.b.limit = 0
    env.b.tick()
    assert env.b.state == 'restored' and not env.b.names()
    assert env.events[-2:] == ['undo_dns','undo_tunnel']


def test_reserved_or_uncertain_never_published(env, monkeypatch):
    with pytest.raises(ValueError):
        env.b.handle(dict(env.data, hostname='admin.example.com'))
    assert not env.events
    env.start()
    monkeypatch.setattr(env.b.api, 'undo_dns', lambda *args: 1/0)
    env.b.limit = 0
    env.b.tick()
    assert env.b.state == 'review' and env.b.journal.exists() and not env.b.names()
    with pytest.raises(ValueError):
        env.b.handle(env.data)


def test_cloudflare_proof_and_conflicts():
    cf = setup.Cloudflare('t'*32)
    calls = []
    def call(method, path):
        calls.append((method,path))
        if path.startswith('zones?'):
            return [dict(id='f'*32,name='example.org', type='full',status='active',account=dict(id='a'*32))]
        if 'dns_records' in path:
            return []
        return [dict(status='active',hosts=['*.example.org'])]
    cf.call = call
    cf.check('example.org','x.example.org')
    assert all(m == 'GET' for m,p in calls)
    for name in ['example.org','a.b.example.org','other.org','127.0.0.1']:
        with pytest.raises(ValueError):
            cf.check('example.org',name)
    cf.call = lambda m,p: [{}] if 'dns_records' in p else call(m,p)
    with pytest.raises(ValueError):
        cf.check('example.org','x.example.org')
    cf.call = lambda m,p: dict(id='b'*32,content='another')
    with pytest.raises(ValueError):
        cf.undo_dns('a'*32, dict(id='b'*32,content='original'))


def test_dynamic_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(host, 'DOMAIN_ROOT', tmp_path)
    owner = os.geteuid()
    folder = tmp_path / str(owner)
    folder.mkdir()
    manifest = dict(route_domains=[],domain_registry=owner,guard=dict(adapter_uid=owner+1,observer_uid=owner+2))
    names = folder / 'active.json'
    names.write_text(json.dumps(['ready.example.org']))
    names.chmod(0o644)
    if owner > 0:
        assert host._delegated(manifest,'ready.example.org')
        assert not host._delegated(manifest,'other.ready.example.org')
    names.chmod(0o666)
    with pytest.raises(ValueError):
        host._effective_domains(manifest)
