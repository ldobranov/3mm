"""An administrator may enable a subset of a publisher's fixed public HTTP endpoints."""
import json
import os
import secrets
import stat
import time

from components.system_runtime import destination_pool as pool, managed_services as host
from deployment.component_store import _write

require = host._require


def initial(name, policy):
    return dict(boundary=host._sha(host._json([name, policy])), revision=0, enabled=[])


def validate(name, policy, state):
    require(type(state) is dict and state.keys() == {'boundary', 'revision', 'enabled'}
            and state['boundary'] == initial(name, policy)['boundary']
            and type(state['revision']) is int and 0 <= state['revision'] < 2**53
            and type(state['enabled']) is list and len(state['enabled']) <= len(policy['endpoints']))
    for i, target in enumerate(state['enabled']):
        require(pool.source(target) in policy['endpoints'] and target not in state['enabled'][:i])
    require(state['revision'] >= len(state['enabled']))
    return state


def read(name, policy, *, listener=False):
    """The listener never caches grants. Both readers accept only one closed format."""
    if not listener:
        raw = host._read(pool.file(name).with_name('network.json'))
    else:
        path = host.STATE / '.destinations' / name / 'network.json'
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
            st = os.fstat(f.fileno())
            require(stat.S_ISREG(st.st_mode) and not st.st_uid and not st.st_mode & 0o022
                    and st.st_nlink == 1 and 0 < st.st_size <= 65536)
            raw = f.read(65537)
            require(len(raw) == st.st_size)
    data = json.loads(raw)
    require(raw == host._json(data))
    return validate(name, policy, data)


def check(name, policy, target, *, listener=False):
    state = None
    if target['kind'] != 'application' and 'endpoints' in policy:
        state = read(name, policy, listener=listener)
    pool.check(policy, target, enabled=state['enabled'] if state else None)
    return state


def options(name, policy):
    if 'endpoints' not in policy:
        return dict(local_ports=policy['local_ports'], lan_ports=policy['lan_ports'])
    rows = read(name, policy)['enabled']
    lan = [r for r in rows if r['kind'] == 'lan']
    return dict(local_ports=sorted(r['port'] for r in rows if r['kind'] == 'local'),
                lan_ports=sorted({r['port'] for r in lan}), lan_targets=lan)


def handle(data, database, epoch, journal, manifest, rows):
    name = data['service']
    policy = manifest['automatic']
    require('endpoints' in policy)
    state = read(name, policy)
    entries = [dict(source=item, enabled=item in state['enabled'],
                    destination=next((k for k, v in rows.items() if v.get('source') == item), None))
               for item in policy['endpoints']]
    require(host._admission(database, data) == epoch)
    result = dict(request_id=data['request_id'])
    if data['action'] == 'host_destinations':
        return dict(result, entries=entries)
    require(not os.path.lexists(journal / '.guard') and not any(journal.glob('*.pending')))
    target, enabled = data['source'], data['enabled']
    entry = next((r for r in entries if r['source'] == target), None)
    require(entry is not None and entry['enabled'] != enabled)
    if enabled:
        pool.check(policy, target, enabled=[target])
    pending = journal / (name + '.network-plan')
    identity = dict(data, action='host_destination_preview')
    identity.pop('plan_id', None)
    revision = host._sha(host._json([identity, epoch, manifest, rows, state]))
    result.update(source=target, enabled=enabled, destination=entry['destination'])
    if data['action'] == 'host_destination_preview':
        result.update(plan_id=secrets.token_hex(32), expires_at=int(time.time()) + 120)
        _write(pending, host._json(dict(result, revision=revision)))
        return result
    plan = host._object(pending)
    require(plan['revision'] == revision and plan['plan_id'] == data['plan_id']
            and host._manifest(name) == manifest and read(name, policy) == state
            and host._admission(database, data) == epoch
            and plan['expires_at'] - 120 <= time.time() < plan['expires_at'])
    if enabled:
        state['enabled'].append(target)
    else:
        state['enabled'].remove(target)
    state['revision'] += 1
    raw = host._json(validate(name, policy, state))
    path = pool.file(name).with_name('network.json')
    _write(path, raw, mode=0o644)
    path.chmod(0o644)
    return dict(result, status='applied')


def valid_response(payload, value):
    def entry(item):
        return (type(item) is dict and type(item.get('enabled')) is bool
                and pool.source(item.get('source'))['kind'] in ('lan', 'local')
                and (item['destination'] is None or item['destination'] != 'absent'
                     and host._matches(host.ROUTE_LABEL, item['destination'])))
    fields = {'source', 'enabled', 'destination'}
    if payload['action'] == 'host_destinations':
        items = value.get('entries')
        return (value.keys() == {'request_id', 'entries'} and type(items) is list and len(items) <= 32
                and all(type(r) is dict and r.keys() == fields and entry(r) for r in items)
                and len({host._json(r['source']) for r in items}) == len(items))
    if not (fields <= value.keys() and entry(value) and value['source'] == payload['source']
            and value['enabled'] is payload['enabled']):
        return False
    if payload['action'] == 'host_destination_preview':
        return (value.keys() == fields | {'request_id', 'plan_id', 'expires_at'}
                and host._matches(host.HASH, value['plan_id']) and type(value['expires_at']) is int
                and 0 < value['expires_at'] < 2**53)
    return value.keys() == fields | {'request_id', 'status'} and value['status'] == 'applied'
