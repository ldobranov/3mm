"""Permanent names for delegated HTTP origins. Only the operator's peers may attest route state."""
import os
from contextlib import closing
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
import secrets
import sqlite3
import time

from components.system_runtime import managed_services as host
from components.system_runtime import destination_pool as pool
from components.system_runtime import destination_policy as network
from deployment.component_store import _write

require = host._require
KINDS = ('application', 'local', 'lan')
PRIVATE = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))


def endpoints(origins):
    """Compile operator input only. Never accept addresses from a client."""
    require(type(origins) is dict and 1 <= len(origins) <= 30)
    targets = {}
    health = set()
    for key, row in origins.items():
        require(host._matches(host.NAME, key) and type(row) is dict and row.get('kind') in KINDS + ('slot',)
                and host._matches(host.HASH, row.get('health')) and row['health'] not in health)
        health.add(row['health'])
        fields = {'kind', 'health'}
        if row['kind'] == 'application':
            fields.update(('module', 'package'))
            require(host._matches(r'[a-z0-9][a-z0-9.-]{1,159}', row.get('module'))
                    and type(row.get('package')) is int and 0 < row['package'] < 2**63)
        if 'socket' in row:
            require(row['kind'] != 'lan' and row.keys() == fields | {'socket'}
                    and host._matches(r'/(?:[A-Za-z0-9_-]+/)+[A-Za-z0-9_-]+\.sock', row['socket'])
                    and len(row['socket']) <= 107)
            target = 'unix:' + row['socket'] + ':'
        else:
            require(row['kind'] != 'slot' and row.keys() == fields | {'ip', 'port'} and type(row['ip']) is str
                    and type(row['port']) is int and 1 <= row['port'] <= 65535
                    and row['port'] not in (22, 53, 2375, 2376, 5432, 6379, 8080))
            ip = IPv4Address(row['ip'])
            require(str(ip) == row['ip'])
            if row['kind'] == 'lan':
                require(any(ip in net for net in PRIVATE) and int(ip) % 256 not in (0, 255))
            else:
                require(str(ip) == '127.0.0.1' and row['port'] >= 1024)
            target = f"{ip}:{row['port']}"
        require(target not in targets.values())
        targets[key] = target
    return targets


def registry(name):
    path = host.STATE / '.journal' / (name + '.destinations')
    if not os.path.lexists(path):
        return {}
    host._trusted(host.STATE, True)
    host._trusted(path.parent, True)
    rows = host._object(path)
    require(type(rows) is dict and len(rows) <= 30)
    return rows


def registrations(name, manifest):
    rows = registry(name)
    if 'automatic' in manifest:
        dynamic = pool.bindings(name)
        require(not rows.keys() & dynamic.keys())
        require(all(manifest['origins'][v['origin']]['kind'] != 'slot' for v in rows.values()))
        require(all(manifest['origins'][v['origin']]['kind'] == 'slot' for v in dynamic.values()))
        rows.update(dynamic)
    return rows


def expand(name, manifest):
    origins = manifest['origins']
    endpoints(origins)
    require(type(manifest.get('profiles')) is dict)
    profiles = manifest['profiles'].copy()
    require('route_domains' in manifest and 2 <= len(profiles) <= 32 - len(origins)
            and not set(profiles.values()).intersection(host._sha(host._json(o)) for o in origins.values()))
    require('_sources' not in manifest and '_retired' not in manifest)
    reserved = pool.slots(name, manifest['automatic']) if 'automatic' in manifest else {}
    require({k: v for k, v in origins.items() if v['kind'] == 'slot'} == reserved)
    if 'endpoints' in manifest.get('automatic', {}):
        require(origins == reserved)
    sources = {}
    retired = []
    for alias, item in registrations(name, manifest).items():
        require(host._matches(host.ROUTE_LABEL, alias) and alias != 'absent' and alias not in profiles
                and item['origin'] in origins and item['digest'] == host._sha(host._json(origins[item['origin']]))
                and item['digest'] not in profiles.values())
        profiles[alias] = item['digest']
        if pool.retired(item):
            require(item['origin'] in reserved and host.lifecycle(manifest))
            retired.append(alias)
        if item['origin'] in reserved:
            sources[item['origin']] = pool.source(item['source'])
    if reserved:
        manifest = dict(manifest, _sources=sources)
    if retired:
        manifest = dict(manifest, _retired=sorted(retired))
    return dict(manifest, profiles=profiles)


def active(database, row):
    if row['kind'] != 'application':
        return True
    try:
        with closing(sqlite3.connect(Path(database).as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
            return db.execute("""SELECT 1 FROM application_extension_installations
                WHERE module_id=? AND module_package_id=? AND enabled=1 AND status='active'
                  AND authority_mode!='compatibility'""", (row['module'], row['package'])).fetchone() is not None
    except sqlite3.Error:
        raise ValueError('managed_service_refused') from None


def check_target(database, manifest, profile):
    require(profile not in manifest.get('_retired', ()))
    for key, row in manifest['origins'].items():
        if host._sha(host._json(row)) == manifest['profiles'][profile]:
            if row['kind'] == 'slot':
                row = manifest['_sources'][key]
                network.check(manifest['_route']['template'], manifest['automatic'], row)
            require(active(database, row))


def _lifecycle_entry(name, database, manifest, alias, item):
    source = item['source']
    if pool.retired(item):
        state = 'retired'
    else:
        try:
            network.check(name, manifest['automatic'], source)
            state = 'available' if active(database, source) else 'blocked'
        except (ValueError, KeyError, OSError):
            state = 'blocked'
    return dict(origin=item['origin'], destination=alias, kind=source['kind'], state=state)


def _unused(data, manifest, digest):
    """Compare every confirmed binding, never infer disuse from a filtered UI list."""
    from components.system_runtime import managed_access
    evidence = {}
    # Opted-in publishers start with an explicit empty index. Missing is not empty.
    for service, binding in host._created(require_index=True).items():
        if binding['template'] != data['service']:
            continue
        require(binding['operation'] == 'route_publish' and host._bound(service, binding, manifest))
        route = dict(service=service, template=data['service'], hostname=binding['hostname'], intent='provider')
        scoped = dict(manifest, _route=route)
        view = managed_access._remote(service, scoped, data['request_id'])
        require(view['ready'] and view['digest'] != digest and view['outcome'] == 'original')
        managed_access._proof(service, scoped, data['request_id'], view['digest'], view['revision'])
        evidence[service] = [binding, view]
    return evidence


def _retire(data, database, epoch, journal, manifest):
    name = data['service']
    require(host.lifecycle(manifest, data['module_id']))
    rows = pool.bindings(name)
    result = dict(request_id=data['request_id'])
    if data['action'] == 'host_destinations':
        entries = [_lifecycle_entry(name, database, manifest, alias, item) for alias, item in sorted(rows.items())]
        require(host._admission(database, data) == epoch)
        return dict(result, entries=entries)
    require(not os.path.lexists(journal / '.guard') and not any(journal.glob('*.pending')))
    alias = data['destination']
    require(alias in rows and not pool.retired(rows[alias]) and rows[alias]['module'] == data['module_id'])
    row = rows[alias]
    result.update(_lifecycle_entry(name, database, manifest, alias, row))
    pending = journal / (name + '.retirement-plan')
    identity = dict(data, action='host_destination_preview')
    identity.pop('plan_id', None)
    evidence = _unused(data, manifest, row['digest'])
    revision = host._sha(host._json([identity, epoch, manifest, rows, result, evidence]))
    require(host._manifest(name) == manifest and pool.bindings(name) == rows
            and host._admission(database, data) == epoch)
    if data['action'] == 'host_destination_preview':
        result.update(plan_id=secrets.token_hex(32), expires_at=int(time.time()) + 120)
        _write(pending, host._json(dict(result, revision=revision)))
        return result
    plan = host._object(pending)
    require(plan['revision'] == revision and plan['plan_id'] == data['plan_id']
            and plan['expires_at'] - 120 <= time.time() < plan['expires_at'])
    row['retired'] = dict(actor=data['requested_by_user_id'], request_id=data['request_id'], at=int(time.time()))
    path = pool.file(name)
    _write(path, host._json(rows), mode=0o644)
    path.chmod(0o644)
    return dict(result, state='retired', status='retired')


def handle(data, database, epoch, journal):
    name, action = data['service'], data['action']
    manifest, allowed = host._descriptor(dict(data, operation='provider', action='host_route_publishers'))
    require('origins' in manifest)
    if data['operation'] == 'destination_retire':
        return _retire(data, database, epoch, journal, manifest)
    defining = data['operation'] == 'destination_define'
    if defining:
        require('automatic' in manifest and 'destination_define' in allowed)
    rows = registrations(name, manifest)
    if data['operation'] == 'destination_policy':
        require('destination_policy' in allowed and 'automatic' in manifest)
        return network.handle(data, database, epoch, journal, manifest, rows)
    require('destination_add' in allowed)
    registered = {v['origin']: alias for alias, v in rows.items()}
    result = dict(request_id=data['request_id'])
    if action == 'host_destinations':
        if defining:
            policy = manifest['automatic']
            require(host._admission(database, data) == epoch)
            return dict(result, slot=pool.available(manifest, rows), applications=policy['applications'],
                        **network.options(name, policy))
        options = [dict(origin=k, kind=v['kind'], destination=registered.get(k))
                   for k, raw in sorted(manifest['origins'].items())
                   for v in [manifest.get('_sources', {}).get(k, raw)]
                   if v['kind'] != 'slot' and registered.get(k) not in manifest.get('_retired', ())
                   and active(database, v)]
        require(host._admission(database, data) == epoch)
        return dict(result, origins=options)
    key, alias = data['origin'], data['destination']
    require(key in manifest['origins'] and key not in registered and alias not in manifest['profiles']
            and not os.path.lexists(journal / '.guard') and not any(journal.glob('*.pending')))
    row = manifest['origins'][key]
    candidate = host._json(row)
    require((row['kind'] == 'slot') == defining)
    target = row
    access_state = None
    if defining:
        target = data['source']
        access_state = network.check(name, manifest['automatic'], target)
        require(key == pool.available(manifest, rows) and target not in manifest['_sources'].values())
    result.update(origin=key, kind=target['kind'], destination=alias)
    pending = journal / (name + '.destination-plan')
    identity = dict(data, action='host_destination_preview')
    identity.pop('plan_id', None)
    revision = host._sha(host._json([identity, epoch, manifest, rows, access_state]))
    if action == 'host_destination_approve':
        plan = host._object(pending)
        require(plan['revision'] == revision and plan['plan_id'] == data['plan_id']
                and plan['expires_at'] - 120 <= time.time() < plan['expires_at'])
    host._check(host.source_path(name) / 'check', manifest['check'], candidate)
    require(host._manifest(name) == manifest and active(database, target)
            and host._admission(database, data) == epoch)
    if action == 'host_destination_preview':
        result.update(plan_id=secrets.token_hex(32), expires_at=int(time.time()) + 120)
        _write(pending, host._json(dict(result, revision=revision)))
        return result
    require(time.time() < plan['expires_at'])
    rows = pool.bindings(name) if defining else registry(name)
    rows[alias] = dict(origin=key, digest=host._sha(candidate), actor=data['requested_by_user_id'],
                       module=data['module_id'], request_id=data['request_id'], added_at=int(time.time()))
    if defining:
        rows[alias]['source'] = target
        path = pool.file(name)
        _write(path, host._json(rows), mode=0o644)
        path.chmod(0o644)
    else:
        _write(journal / (name + '.destinations'), host._json(rows))
    return dict(result, status='added')


def valid_response(payload, value):
    if payload['operation'] == 'destination_policy':
        return network.valid_response(payload, value)
    def valid(item):
        return (type(item) is dict and host._matches(host.NAME, item.get('origin'))
                and item.get('kind') in KINDS and (item.get('destination') is None or
                host._matches(host.ROUTE_LABEL, item['destination']) and item['destination'] != 'absent'))
    keys = {'origin', 'kind', 'destination'}
    if payload['operation'] == 'destination_retire':
        keys.add('state')
        def entry(r):
            return (valid(r) and host._matches(host.ROUTE_LABEL, r.get('destination'))
                    and r.get('state') in ('available', 'blocked', 'retired'))
        if payload['action'] == 'host_destinations':
            rows = value.get('entries')
            return (value.keys() == {'request_id', 'entries'} and type(rows) is list and len(rows) <= 30
                    and all(entry(r) and r.keys() == keys for r in rows)
                    and all(len({r[k] for r in rows}) == len(rows) for k in ('origin', 'destination')))
        if not entry(value) or value['destination'] != payload['destination']:
            return False
        if payload['action'] == 'host_destination_approve':
            return (value.keys() == keys | {'request_id', 'status'}
                    and value['state'] == value['status'] == 'retired')
        return (value.keys() == keys | {'request_id', 'plan_id', 'expires_at'} and value['state'] != 'retired'
                and host._matches(host.HASH, value['plan_id']) and type(value['expires_at']) is int
                and 0 < value['expires_at'] < 2**53)
    if payload['action'] == 'host_destinations':
        if payload['operation'] == 'destination_define':
            lan = value.get('lan_targets', [])
            return (value.keys() - {'lan_targets'} == {'request_id', 'slot', 'applications', 'local_ports', 'lan_ports'}
                    and type(lan) is list and len(lan) <= 32
                    and all(pool.source(r)['kind'] == 'lan' for r in lan)
                    and len({(r['ip'], r['port']) for r in lan}) == len(lan)
                    and (value['slot'] is None or host._matches(host.NAME, value['slot']))
                    and type(value['applications']) is bool
                    and pool.ports(value['local_ports'], False) == value['local_ports']
                    and pool.ports(value['lan_ports'], True) == value['lan_ports']
                    and ('lan_targets' not in value or {r['port'] for r in lan} == set(value['lan_ports'])))
        rows = value.get('origins')
        return (value.keys() == {'request_id', 'origins'} and type(rows) is list and len(rows) <= 30
                and all(valid(r) and r.keys() == keys for r in rows)
                and len({r['origin'] for r in rows}) == len(rows))
    if not valid(value) or any(value.get(k) != payload[k] for k in ('origin', 'destination')):
        return False
    if payload['action'] == 'host_destination_preview':
        return (value.keys() == keys | {'request_id', 'plan_id', 'expires_at'}
                and host._matches(host.HASH, value['plan_id']) and type(value['expires_at']) is int
                and 0 < value['expires_at'] < 2**53)
    return value.keys() == keys | {'request_id', 'status'} and value['status'] == 'added'
