"""Offline Linux staging only. No live installs, network calls or credentials."""
import argparse
import json
import os
from pathlib import Path
import stat
import tempfile

from components.system_runtime import destination_policy as network, destination_pool as pool
from components.system_runtime import managed_access, managed_services as host
from components.system_runtime import route_publisher as publisher
from deployment.component_store import _fsync, _write


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), 'duplicate JSON key')
    return result


def read_json(path):
    data = host._read(path)
    return json.loads(data, object_pairs_hook=unique)


def render(spec):
    """Compile a closed publisher; by default only applications are available."""
    require(type(spec) is dict and spec.keys() - {'network_access', 'lifecycle'} == {
        'name', 'module', 'version', 'target', 'adapter_uid', 'observer_uid', 'edge_uid',
        'socket_group', 'domains', 'profiles', 'slots', 'management_host', 'pins'
    }, 'unexpected publisher fields')
    name, module, pins = spec['name'], spec['module'], spec['pins']
    require(host._matches(host.ROUTE_LABEL, name) and name != 'absent'
            and host._matches(r'[a-z0-9][a-z0-9.-]{1,159}', module)
            and host._matches(r'[0-9][a-zA-Z0-9.+:~-]{0,63}', spec['version']),
            'invalid publisher identity')
    require(type(pins) is dict and pins.keys() == {'adapter', 'observer', 'adapter_unit', 'observer_unit'}
            and all(host._matches(host.HASH, v) for v in pins.values()), 'invalid transport pins')
    require(type(spec['profiles']) is dict and all(
        type(row) is dict and row.keys() == {'socket', 'health'} for row in spec['profiles'].values()),
        'invalid profile')
    policy = dict(count=spec['slots'], applications=True, local_ports=[], lan_ports=[], networks=[])
    guard = dict(operation='route_change', target=spec['target'],
                 adapter_uid=spec['adapter_uid'], observer_uid=spec['observer_uid'])
    provider = dict(scope='isolated-local-v1', version=spec['version'], guard=guard,
                    binary=pins['adapter'], unit=pins['adapter_unit'], automatic=policy,
                    security=dict(token=True, dns_name=None, port=None),
                    allow={module: ['provider', 'route_change', 'route_publish',
                                    'destination_add', 'destination_define']})
    if 'lifecycle' in spec:
        require(spec['lifecycle'] is True, 'invalid lifecycle opt-in')
        provider['allow'][module].append('destination_retire')
    if 'network_access' in spec:
        access = spec['network_access']
        require(type(access) is dict and access.keys() == {'networks', 'endpoints'}
                and type(access['endpoints']) is list and 1 <= len(access['endpoints']) <= 32,
                'invalid network delegation')
        targets = [pool.source(row) for row in access['endpoints']]
        policy.update(access)
        for kind in ('local', 'lan'):
            policy[kind + '_ports'] = sorted({r['port'] for r in targets if r['kind'] == kind})
        provider['allow'][module].append('destination_policy')
    managed_access.policy(provider)
    require(spec['edge_uid'] not in (guard['adapter_uid'], guard['observer_uid']),
            'edge and peers must be independent')
    unit = pool.listener_unit(name, policy, spec['edge_uid'], spec['socket_group'])
    root = '/var/lib/3mm-routes/' + name
    sockets = {k: spec['profiles'][k]['socket'] for k in sorted(spec['profiles'])}
    fingerprints = {k: v['health'] for k, v in spec['profiles'].items()}
    catalog, fragment = publisher.render(root, sockets, spec['domains'], provider, publisher=name)
    manifest = json.loads(catalog['provider.json'])
    admin = spec['management_host']
    require(host.valid_domain(admin) and not host._delegated(manifest, admin),
            'management must be independent of published names')
    # Validate exactly the same selector and health sets as the runtime.
    publisher.Observer(root, name, manifest, None, None, fingerprints)
    shared = dict(service=name, root=root, descriptor_sha256=host._sha(catalog['provider.json']),
                  selectors=sorted(publisher.selector_digests(manifest)))
    files = {'catalog/' + key: value for key, value in catalog.items()}
    files['edge.locations'] = fragment.encode()
    files['listener.service'] = unit
    files['adapter.json'] = host._json(dict(shared, uid=guard['adapter_uid']))
    files['observer.json'] = host._json(dict(shared, uid=guard['observer_uid'],
        fingerprints=fingerprints, management_host=admin,
        program=pins['observer'], unit=pins['observer_unit']))
    files['publisher.json'] = host._json(spec)
    return files, manifest



def assignments(rows, spec, manifest):
    slots = manifest['origins']
    require(type(rows) is dict and len(rows) <= len(slots), 'invalid destination registry')
    free = sorted(slots)
    used = {}
    for alias, item in rows.items():
        require(host._matches(host.ROUTE_LABEL, alias) and alias not in manifest['profiles']
                and type(item) is dict and item.keys() - {'retired'} == {
                    'actor', 'added_at', 'request_id', 'module', 'origin', 'source', 'digest'}
                and item['module'] == spec['module'] and host._matches(r'[0-9a-f]{32}', item['request_id'])
                and all(type(item[k]) is int and item[k] > 0 for k in ('actor', 'added_at')),
                'invalid destination')
        require(not pool.retired(item) or host.lifecycle(manifest), 'unexpected retirement')
        key = item['origin']
        policy = manifest['automatic']
        source = pool.source(item['source'])
        if source['kind'] == 'application':
            pool.check(policy, source)
        else:
            # Revocation must not free a selector, including on restore.
            require(source in policy.get('endpoints', []), 'undelegated assignment')
        require(key in slots and item['digest'] == host._sha(host._json(slots[key]))
                and key not in used and item['source'] not in used.values(), 'conflicting destination')
        used[key] = item['source']
    require(sorted(used) == free[:len(rows)], 'missing assignment')
    return {**manifest['profiles'], **{alias: row['digest'] for alias, row in rows.items()}}


DIRECTORIES = {'catalog': 0o755, 'routes': 0o750, 'routes/hosts': 0o750,
               'routes/versions': 0o750, 'routes/history': 0o700, 'journal': 0o700, 'bank': 0o750}
BINDINGS = 'bank/bindings.json'
NETWORK = 'bank/network.json'
INDEX = 'journal/.created-routes'


def entries(path):
    return {p.name for p in path.iterdir()}


def snapshot(base, spec):
    """Validate a stopped, single-publisher export. Never follow links to read files."""
    files, manifest = render(spec)
    require(stat.S_IMODE(host._trusted(base, True).st_mode) == 0o700, 'private directory required')
    for folder, mode in DIRECTORIES.items():
        require(stat.S_IMODE(host._trusted(base / folder, True).st_mode) == mode, 'wrong directory mode')
    bank = {'bindings.json'}
    if 'network_access' in spec:
        bank.add('network.json')
        require(stat.S_IMODE(host._trusted(base / NETWORK).st_mode) == 0o644, 'wrong policy mode')
        state = network.validate(spec['name'], manifest['automatic'], read_json(base / NETWORK))
        files[NETWORK] = host._json(state)
    require(entries(base) == {key.split('/')[0] for key in (*files, *DIRECTORIES)}
            and entries(base / 'catalog') == {key.split('/')[1] for key in files if key.startswith('catalog/')}
            and entries(base / 'bank') == bank, 'foreign files')
    for path, data in files.items():
        require(host._read(base / path) == data, 'publisher conflict: ' + path)
    require(stat.S_IMODE((base / 'catalog/check').stat().st_mode) == 0o755,
            'wrong checker mode')
    require(stat.S_IMODE(host._trusted(base / BINDINGS).st_mode) == 0o644,
            'listener cannot read assignments')
    files[BINDINGS] = host._read(base / BINDINGS)
    rows = json.loads(files[BINDINGS], object_pairs_hook=unique)
    profiles = assignments(rows, spec, manifest)
    root = base / 'routes'
    table = publisher.Table(root, spec['name'], manifest)
    require(entries(root) in ({'versions', 'hosts', 'history'},
                              {'versions', 'hosts', 'history', 'writer.lock'}), 'unexpected route data')
    if 'writer.lock' in entries(root):
        lock = root / 'writer.lock'
        require(host._trusted(lock).st_size == 0, 'invalid writer lock')
        files['routes/writer.lock'] = b''
    versions = {}
    for folder in (root / 'versions').iterdir():
        host._trusted(folder, True)
        marker, = folder.iterdir()
        require(host._matches(host.HASH, folder.name) and marker.name in profiles.values()
                and host._trusted(marker).st_size == 0, 'invalid selector')
        versions[folder.name] = marker.name
        files[str(marker.relative_to(base))] = b''
    history = {}
    revisions = set()
    for path in (root / 'history').iterdir():
        record = read_json(path)
        route = record['route']
        address = route['hostname']
        require(set(record) == {'route', 'original', 'changed', 'restored'}
                and set(route) == {'hostname', 'template', 'intent', 'service'}
                and host._matches(r'[0-9a-f]{32}', path.name) and host._delegated(manifest, address)
                and route['template'] == spec['name'] and route['intent'] in ('route_publish', 'route_change')
                and host._matches(host.ROUTE_LABEL, route['service']), 'invalid transaction')
        for phase in ('original', 'changed', 'restored'):
            digest, revision = record[phase]
            require(digest in profiles.values() and host._matches(host.HASH, revision)
                    and versions.get(revision, digest) == digest, 'inconsistent transaction')
            if phase != 'original':
                require(revision not in revisions, 'duplicate revision')
                revisions.add(revision)
        require(record['original'][0] == record['restored'][0]
                and record['changed'][0] != record['original'][0]
                and (record['changed'][0] != table.absent
                     or host.lifecycle(manifest) and route['intent'] == 'route_change')
                and record['changed'][1] in versions
                and (record['original'][1] in versions or record['original'] == [
                    table.absent, host._sha(b'absent:' + address.encode())]), 'incomplete transaction')
        history[path.name] = record
        files[str(path.relative_to(base))] = host._json(record)
    require(versions.keys() <= revisions, 'orphan selector')
    files[INDEX] = host._read(base / INDEX)
    index = json.loads(files[INDEX], object_pairs_hook=unique)
    require(type(index) is dict and len(index) <= host.MAX_ROUTES and all(
        host._matches(r'[0-9a-f]{32}', rid) for rid in index.values())
        and entries(base / 'journal') == {'.created-routes', *index.values()},
        'incomplete or non-isolated receipt export')
    active = {}
    for service, rid in index.items():
        path = 'journal/' + rid
        record = read_json(base / path)
        summary, identity = record['summary'], record['identity']
        address = summary['hostname']
        require(host._matches(host.ROUTE_LABEL, service) and summary['service'] == service
                and summary['template'] == spec['name'] and summary['target'] == spec['target']
                and summary['operation'] == 'route_publish' and identity['request_id'] == rid
                and identity['service'] == service and identity['operation'] == 'route_publish'
                and record['result']['request_id'] == rid
                and history[rid]['changed'] == [profiles[summary['profile']], record['result_revision']]
                and history[rid]['route']['intent'] == 'route_publish'
                and identity['module_id'] == spec['module'] and record['result']['status'] == 'applied'
                and host._delegated(manifest, address) and address not in active
                and history[rid]['route']['hostname'] == address
                and history[rid]['route']['service'] == service, 'invalid route receipt')
        previous = record['manifest']
        require(previous['guard'] == manifest['guard']
                and previous['profiles'][summary['profile']] == profiles[summary['profile']],
                'different publisher or publication')
        for origin, source in previous.get('_sources', {}).items():
            require(any(row['origin'] == origin and row['source'] == source
                        and previous['profiles'].get(alias) == row['digest']
                        for alias, row in rows.items()), 'reassigned destination')
        active[address] = service
        files[path] = host._json(record)
    links = {}
    for pointer in (root / 'hosts').iterdir():
        address = pointer.name
        require(host._delegated(manifest, address) and pointer.is_symlink(), 'invalid route pointer')
        digest, revision = table.state(address)
        parked = digest == table.absent and address in active and host.lifecycle(manifest)
        require(not any(pool.retired(item) and item['digest'] == digest for item in rows.values()),
                'retired destination still in use')
        require((parked or (digest != table.absent) == (address in active)) and any(
            row['route']['hostname'] == address
            and (not parked or row['route']['intent'] == 'route_change')
            and (address not in active or row['route']['service'] == active[address])
            and [digest, revision] in (row['changed'], row['restored']) for row in history.values()),
            'route and receipt disagree')
        links[address] = revision
    require(active.keys() <= links.keys() and set(links) == {
        row['route']['hostname'] for row in history.values()}, 'missing route pointer')
    return files, links


def fingerprint(state):
    files, links = state
    return host._sha(host._json([{k: host._sha(v) for k, v in files.items()}, links]))


def materialize(output, spec, state):
    """Build privately, validate, and publish by a single rename in a trusted parent."""
    import fcntl
    parent = output.parent
    host._trusted(parent, True)
    fd = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not os.path.lexists(output), 'destination already exists')
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            base = Path(tmp) / 'bundle'
            base.mkdir(mode=0o700)
            for path, mode in DIRECTORIES.items():
                (base / path).mkdir()
                (base / path).chmod(mode)
            files, links = state
            for key, data in files.items():
                path = base / key
                if key.startswith('routes/versions/'):
                    path.parent.mkdir(mode=0o750)
                    path.parent.chmod(0o750)
                mode = 0o755 if key == 'catalog/check' else 0o600 if key.startswith(
                    ('journal/', 'routes/history/')) else 0o644
                _write(path, data, mode)
                path.chmod(mode)
            for name, revision in links.items():
                (base / 'routes/hosts' / name).symlink_to('../versions/' + revision)
            require(snapshot(base, spec) == state, 'staging verification failed')
            for path in ('routes/hosts', 'routes/versions', 'routes', '.'):
                _fsync(base / path)
            base.rename(output)
            _fsync(parent)
    finally:
        os.close(fd)


def prepare(spec, output):
    if os.path.lexists(output):
        return fingerprint(snapshot(output, spec))
    files, manifest = render(spec)
    if 'network_access' in spec:
        files[NETWORK] = host._json(network.initial(spec['name'], manifest['automatic']))
    files.update({BINDINGS: b'{}', INDEX: b'{}'})
    materialize(output, spec, (files, {}))
    return fingerprint((files, {}))


def copy_verified(spec, source, output, expected=None):
    state = snapshot(source, spec)
    digest = fingerprint(state)
    require(expected is None or digest == expected, 'backup fingerprint mismatch')
    require(not output.resolve().is_relative_to(source.resolve()), 'nested output')
    materialize(output, spec, state)
    return digest


def upgrade(spec, source, output, expected):
    """Opt a verified offline export into additional controls. Never edit it in place."""
    host._trusted(source, True)
    previous = read_json(source / 'publisher.json')
    files, links = snapshot(source, previous)
    require(fingerprint((files, links)) == expected, 'backup fingerprint mismatch')
    require(not output.resolve().is_relative_to(source.resolve()), 'nested output')
    rendered, manifest = render(spec)
    additions = spec.keys() - previous.keys()
    require(additions and additions <= {'lifecycle', 'network_access'}
            and host._json({k: v for k, v in spec.items() if k not in additions}) == host._json(previous),
            'only explicit new publisher controls may be added')
    # Selector bytes, checker and edge locations must remain identical. Preserve
    # receipts (including their original manifests), bindings and existing grants.
    mutable = {'publisher.json', 'catalog/provider.json', 'adapter.json', 'observer.json'}
    if 'network_access' in additions:
        mutable.add('listener.service')
        files[NETWORK] = host._json(network.initial(spec['name'], manifest['automatic']))
    for path, data in rendered.items():
        require(path in mutable or files[path] == data, 'publisher conflict: ' + path)
        files[path] = data
    materialize(output, spec, (files, links))
    return fingerprint((files, links))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('spec', type=Path)
    commands = parser.add_subparsers(dest='operation', required=True)
    for operation in ('prepare', 'verify', 'backup', 'restore', 'upgrade'):
        cmd = commands.add_parser(operation)
        cmd.add_argument('directory', type=Path)
        if operation in ('backup', 'restore', 'upgrade'):
            cmd.add_argument('output', type=Path)
        if operation in ('restore', 'upgrade'):
            cmd.add_argument('--sha256', required=True)
    args = parser.parse_args()
    try:
        spec = read_json(args.spec)
        if args.operation == 'prepare':
            digest = prepare(spec, args.directory)
        elif args.operation == 'verify':
            digest = fingerprint(snapshot(args.directory, spec))
        elif args.operation == 'upgrade':
            digest = upgrade(spec, args.directory, args.output, args.sha256)
        else:
            digest = copy_verified(spec, args.directory, args.output, getattr(args, 'sha256', None))
    except (OSError, KeyError, TypeError, ValueError, RecursionError, IndexError) as exc:
        parser.error('refused: ' + str(exc))
    print(digest)


if __name__ == '__main__':
    main()
