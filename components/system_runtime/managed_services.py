"""Local managed services. The trusted operator supplies complete, pinned providers.

Only the Core UID may submit typed requests. A service is NOT made manageable
by discovery. No package manager, helper shell, user path, URL or raw config.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from contextlib import closing
import stat
import subprocess
import time

from deployment.component_store import _fsync, _write, release_mutation_lock
from components.system_runtime.hardware_interfaces import admin_revision

CATALOG = Path('/etc/3mm/managed-services')
UNITS = Path('/etc/systemd/system')
STATE = Path('/var/lib/3mm-managed-services')
LAN_TLS = 'additional-lan-tls-v1'
LAN_OPS = frozenset({'install', 'start', 'stop', 'restart', 'security', 'tls_issue', 'tls_renew'})
DESTINATION_ACTIONS = ('host_destinations', 'host_destination_preview', 'host_destination_approve')
PUBLISHER_ACTIONS = ('host_publisher_preview', 'host_publisher_approve')
ACTIONS = frozenset({*DESTINATION_ACTIONS, *PUBLISHER_ACTIONS, 'host_preview', 'host_apply', 'host_receipt', 'host_security', 'host_provider', 'host_confirm', 'host_routes',
                     'host_route_templates', 'host_route_publishers', 'host_prepare_credential', 'host_stage_credential'})
GUARD_OPERATIONS = ('tunnel_connect', 'tunnel_create', 'dns_change', 'route_change', 'access_change')
CREATION = ('route_create', 'route_publish')
EXTERNAL = GUARD_OPERATIONS + CREATION
CATALOG_READS = ('host_routes', 'host_route_templates', 'host_route_publishers')
SECURITY_OPS = ('tls_issue', 'tls_renew', 'token_activate', 'token_revoke')
LOCAL_DNS = r'(?!xn--)[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?\.(?:local|localhost|test|home\.arpa)'
OPS = ('install', 'start', 'stop', 'restart', 'configure') + SECURITY_OPS + EXTERNAL
NAME = r'[a-z][a-z0-9-]{0,47}'
HASH = r'[0-9a-f]{64}'
LABEL_KEY = r'[a-z][a-zA-Z0-9_.-]{0,95}'
MAX_ROUTES = 64
# A health GET renders a real page. Leave room in the observer RPC for
# loopback TLS, the separate denial check and the 2 s management check.
ROUTE_HEALTH_SECONDS = 4
ROUTE_PROOF_SECONDS = ROUTE_HEALTH_SECONDS + 4
ROUTE_LABEL = r'(?!xn--)[a-z](?:[a-z0-9-]{0,46}[a-z0-9])?'
DOMAIN = r'(?:(?!xn--)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}'
ROUTE_SUFFIX = r'(?=.{1,190}$)' + DOMAIN


def _require(ok):
    if not ok:
        raise ValueError('managed_service_refused')


def _matches(pattern, value):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def valid_domain(value):
    return type(value) is str and len(value) <= 253 and _matches(DOMAIN, value)


def _domains(rows):
    if type(rows) is not list or not 1 <= len(rows) <= 16:
        return False
    seen = set()
    for row in rows:
        if (type(row) is not dict or row.keys() != {'domain', 'apex', 'subdomains'}
                or not valid_domain(row['domain']) or row['domain'] in seen
                or type(row['apex']) is not bool or type(row['subdomains']) is not bool
                or not (row['apex'] or row['subdomains'])
                or row['subdomains'] and len(row['domain']) > 251):
            return False
        seen.add(row['domain'])
    return True


DOMAIN_ROOT = Path('/var/lib/3mm-domains')


def _effective_domains(manifest):
    """Only the independently pinned enrolment UID may add exact hostnames."""
    if 'domain_registry' not in manifest:
        return manifest['route_domains']
    owner = manifest['domain_registry']
    _require(type(owner) is int and 0 < owner < 2**32 - 1 and manifest['route_domains'] == []
             and owner not in (manifest['guard']['adapter_uid'], manifest['guard']['observer_uid']))
    path = DOMAIN_ROOT / str(owner) / 'active.json'
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        info = os.fstat(f.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == owner and info.st_nlink == 1
                 and not info.st_mode & 0o022 and 0 < info.st_size <= 8192)
        names = json.loads(f.read(8193))
    _require(type(names) is list and len(names) <= 16)
    rows = [dict(domain=n, apex=True, subdomains=False) for n in names]
    _require(not rows or _domains(rows))
    return rows


def _delegated(manifest, hostname):
    if not valid_domain(hostname):
        return False
    parent = hostname.partition('.')[2]
    return any(zone['apex'] and hostname == zone['domain'] or zone['subdomains'] and parent == zone['domain']
               for zone in _effective_domains(manifest))


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def validate_request(data):
    fields = {'action', 'requested_by_user_id', 'session_id', 'binding', 'module_id', 'service', 'operation', 'request_id'}
    _require(type(data) is dict and type(data.get('action')) is str and data['action'] in ACTIONS)
    if data['action'] in PUBLISHER_ACTIONS:
        from components.system_runtime import publisher_setup
        fields.update(('hostname', 'endpoints'))
        if data['action'] == 'host_publisher_approve':
            fields.add('plan_id')
            _require(_matches(HASH, data.get('plan_id')))
        _require(fields == data.keys())
        publisher_setup.validate(data)
    if data['action'] in DESTINATION_ACTIONS[1:]:
        if data.get('operation') in ('destination_define', 'destination_policy'):
            from components.system_runtime.destination_pool import source
            fields.add('source')
            source(data.get('source'))
        if data.get('operation') == 'destination_policy':
            fields.add('enabled')
            _require(type(data.get('enabled')) is bool and data['source']['kind'] != 'application')
        elif data.get('operation') == 'destination_retire':
            fields.add('destination')
            _require(_matches(ROUTE_LABEL, data.get('destination')) and data['destination'] != 'absent')
        else:
            fields.update(('origin', 'destination'))
            _require(_matches(NAME, data.get('origin')) and _matches(ROUTE_LABEL, data.get('destination'))
                     and data['destination'] != 'absent')
        if data['action'] == 'host_destination_approve':
            fields.add('plan_id')
            _require(_matches(HASH, data.get('plan_id')))
    if data['action'] in ('host_preview', 'host_apply', 'host_confirm'):
        fields.add('profile')
        if data.get('operation') == 'route_publish':
            fields.add('hostname')
            _require(valid_domain(data.get('hostname')))
        if data.get('operation') in CREATION:
            fields.add('template')
            _require(_matches(NAME, data.get('template')) and _matches(ROUTE_LABEL, data.get('service')))
    if data['action'] in ('host_apply', 'host_confirm'):
        fields.add('plan_id')
        _require(_matches(HASH, data.get('plan_id')))
    if data['action'] == 'host_stage_credential':
        fields.update(('wrapped', 'challenge', 'expires_at'))
        _require(_matches(r'[0-9a-f]{768}', data.get('wrapped')) and _matches(HASH, data.get('challenge'))
                 and type(data.get('expires_at')) is int and 0 < data['expires_at'] < 2**53)
    _require(data.keys() == fields and type(data['requested_by_user_id']) is int
             and type(data['session_id']) is int and 0 < data['session_id'] < 2**63
             and 0 < data['requested_by_user_id'] < 2**63 and _matches(HASH, data['binding'])
             and _matches(r'[a-z0-9][a-z0-9.-]{1,159}', data['module_id'])
             and (data['service'] is None if data['action'] in ('host_route_templates', 'host_route_publishers') else
                  _matches(NAME, data['service']) or data['action'] == 'host_routes' and data['service'] is None)
             and data['operation'] in {
                 **dict.fromkeys(DESTINATION_ACTIONS, ('destination_add', 'destination_define', 'destination_policy',
                                                       'destination_retire')),
                 'host_routes': ('provider',), 'host_route_templates': ('provider',), 'host_route_publishers': ('provider',),
                 'host_security': ('security',), 'host_provider': ('provider',),
                 'host_prepare_credential': ('token_activate',), 'host_stage_credential': ('token_activate',),
             }.get(data['action'], OPS)
             and _matches(r'[a-f0-9]{32}', data['request_id']))
    if 'profile' in data:
        _require(_matches(NAME, data['profile']) if data['operation'] in EXTERNAL + ('configure',) else data['profile'] is None)


def _trusted(path, directory=False):
    st = path.lstat()
    _require(st.st_uid == os.geteuid() and not st.st_mode & 0o022)
    _require(stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
    return st


def _read(path, limit=65536, digest=None):
    info = _trusted(path)
    _require(0 < info.st_size <= limit)
    data = path.read_bytes()
    _require(len(data) == info.st_size and (digest is None or _sha(data) == digest))
    return data


def _object(path):
    from backend.applications.authority.context import _unique_object
    return json.loads(_read(path), object_pairs_hook=_unique_object)


def _unit(name):
    return '3mm-managed-' + name + '.service'


def _systemctl(*args):
    return subprocess.run(['/usr/bin/systemctl', '--system', '--no-pager', '--no-ask-password', *args],
                          timeout=5, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=True, env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'}).stdout


def _status(name):
    unit = _unit(name)
    fields = _systemctl('show', '--property=Id,LoadState,ActiveState,InvocationID,FragmentPath,'
                        'DropInPaths,NeedDaemonReload,Transient,User', '--', unit).decode('ascii')
    values = dict(line.split('=', 1) for line in fields.splitlines())
    _require(values['Id'] == unit and values['LoadState'] == 'loaded'
             and values['FragmentPath'] == str(UNITS / unit) and values['DropInPaths'] == ''
             and values['NeedDaemonReload'] == values['Transient'] == 'no'
             and _matches(r'[a-z_][a-z0-9_-]{0,30}', values['User']) and values['User'] != 'root'
             and values['ActiveState'] in ('active', 'inactive'))
    return values['ActiveState'], values.get('InvocationID', '')


def _check(path, digest, candidate):
    # Provider-owned checker reads only the pinned candidate on stdin.
    _read(path, 4 * 1024 * 1024, digest)
    identity = dict(user=65534, group=65534, extra_groups=[]) if os.geteuid() == 0 else {}
    subprocess.run([str(path)], input=candidate, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=3, cwd='/', env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'}, **identity)


def _check_admin_fallback():
    # This profile can add a second listener, never replace the normal panel.
    # Only use the fixed local handoff probe; never follow redirects.
    conn = http.client.HTTPConnection('127.0.0.1', 8080, timeout=2)
    try:
        conn.request('HEAD', '/.well-known/3mm-admin-ready')
        with conn.getresponse() as reply:
            _require(reply.status == 204)
    except http.client.HTTPException:
        raise ValueError('managed_service_refused') from None
    finally:
        conn.close()


def _lan_revision(name, manifest, state, revision):
    from components.system_runtime import managed_security
    status, pair_revision = managed_security.inspect(name, manifest, 'security', state, ())
    _require(status['not_after'] is not None and time.time() < status['not_after'])
    return _sha(_json([revision, pair_revision]))


def source_path(name):
    # Only the installer-owned empty slot can materialize a catalog in State.
    # The helper never has write access to /etc or the unit directory.
    src = CATALOG / name
    if name == 'device-routes' and (src / '.bootstrap').is_file():
        _require(not os.path.lexists(src / 'provider.json'))
        return STATE / name
    return src


def _manifest(name):
    manifest = _object(source_path(name) / 'provider.json')
    _require(type(manifest) is dict)
    if 'origins' in manifest:
        from components.system_runtime import destinations
        return destinations.expand(name, manifest)
    return manifest


def _candidate(src, manifest, profile):
    digest = manifest['profiles'][profile]
    for origin in manifest.get('origins', {}).values():
        if _sha(_json(origin)) == digest:
            return _json(origin)
    return _read(src / (profile + '.conf'), digest=digest)


def _descriptor(data):
    name, op = data['service'], data['operation']
    src = source_path(name)
    for folder in (CATALOG, CATALOG / name, src):
        _trusted(folder, True)
    manifest = _manifest(name)
    _require('automatic' not in manifest or 'origins' in manifest)
    _require(type(manifest) is dict and manifest.keys() - {'security', 'guard', 'display', 'route_suffix', 'route_domains', 'domain_registry', 'origins', 'automatic', '_sources', '_retired'} == {
        'version', 'binary', 'unit', 'check', 'profiles', 'default', 'allow', 'scope'})
    lan = manifest['scope'] == LAN_TLS
    _require((lan or manifest['scope'] == 'isolated-local-v1')
             and _matches(r'[0-9][a-zA-Z0-9.+:~-]{0,63}', manifest['version']))
    if lan:
        from components.system_runtime import managed_security
        tls = managed_security._policy(manifest)
        _require('guard' not in manifest and not tls['token'] and tls['dns_name'] is not None
                 and op in LAN_OPS and type(manifest['profiles']) is dict and len(manifest['profiles']) == 1
                 and type(manifest['allow']) is dict and all(
                     type(ops) is list and all(type(item) is str and item in LAN_OPS for item in ops)
                     for ops in manifest['allow'].values()))
    if 'guard' in manifest:
        from components.system_runtime import managed_access
        guard = managed_access.policy(manifest)
        _require(op in (guard['operation'], 'provider', 'install', 'security', 'token_activate', 'token_revoke')
                 or op == 'route_create' and 'route_suffix' in manifest
                 or op == 'route_publish' and 'route_domains' in manifest)
    else:
        _require(op not in EXTERNAL + ('provider',))
    for key in ('binary', 'unit', 'check'):
        _require(_matches(HASH, manifest[key]))
    profiles = manifest['profiles']
    _require(type(profiles) is dict and 1 <= len(profiles) <= 32
             and all(_matches(NAME, k) and _matches(HASH, v) for k, v in profiles.items())
             and len(set(profiles.values())) == len(profiles) and manifest['default'] in profiles)
    _require(type(manifest['allow']) is dict)
    permitted = manifest['allow'][data['module_id']]
    _require(type(permitted) is list and op in permitted and all(
        p in OPS + ('security', 'provider', 'web_stage', 'destination_add', 'destination_define',
                    'destination_policy', 'destination_retire') for p in permitted))
    template = 'route_suffix' in manifest
    discovery = data['action'] in CATALOG_READS
    publisher = 'route_domains' in manifest
    _require('domain_registry' not in manifest or publisher)
    if 'display' in manifest or discovery or template or publisher:
        from components.system_runtime import managed_security
        _require(not lan and 'guard' in manifest and manifest['guard']['operation'] == 'route_change'
                 and managed_security._policy(manifest)['token'])
        display = manifest.get('display', {})
        _require(type(display) is dict and display.keys() <= {'label_key', 'description_key', 'profiles'})
        labels = display.get('profiles', {})
        _require(type(labels) is dict and labels.keys() <= profiles.keys()
                 and all(_matches(LABEL_KEY, key) for key in labels.values())
                 and all(_matches(LABEL_KEY, display[k]) for k in display.keys() - {'profiles'}))
        if template:
            _require(_matches(ROUTE_SUFFIX, manifest['route_suffix']) and len(profiles) >= 2)
        if publisher:
            _require(not template and _domains(_effective_domains(manifest)) and len(profiles) >= 2)
        if discovery or (template or publisher) and op in CREATION + ('route_change', 'provider'):
            _require('provider' in permitted and 'route_change' in permitted and len(profiles) >= 2)
            if op == 'route_create' or data['action'] == 'host_route_templates':
                _require(template and 'route_create' in permitted)
            if op == 'route_publish' or data['action'] == 'host_route_publishers':
                _require(publisher and 'route_publish' in permitted)
            for profile in profiles:
                _candidate(src, manifest, profile)
    return manifest, permitted


def _created(*, require_index=False):
    """Only confirmed receipts make a virtual service visible, including after a crash."""
    journal = STATE / '.journal'
    index = journal / '.created-routes'
    if not os.path.lexists(index):
        _require(not require_index)
        return {}
    _trusted(STATE, True)
    _trusted(journal, True)
    ids = _object(index)
    _require(type(ids) is dict and len(ids) <= MAX_ROUTES)
    result = {}
    for service, rid in ids.items():
        _require(_matches(ROUTE_LABEL, service) and _matches(r'[a-f0-9]{32}', rid))
        record = _object(journal / rid)
        summary = record['summary']
        _require(summary['operation'] in CREATION and summary['service'] == service
                 and record['identity']['request_id'] == rid and _matches(NAME, summary['template']))
        if record['result']['status'] == 'applied':
            result[service] = dict(template=summary['template'], operation=summary['operation'], hostname=summary['hostname'],
                                   target=summary['target'], request_id=rid, module_id=record['identity']['module_id'])
    _require(not require_index or result.keys() == ids.keys())
    return result


def register_route(journal, record):
    # Called under the global guard before the atomic 'applied' receipt write.
    routes = _created()
    name = record['summary']['service']
    _require(name not in routes and not os.path.lexists(CATALOG / name) and len(routes) < MAX_ROUTES)
    _require(all(r['hostname'] != record['summary']['hostname'] for r in routes.values()))
    ids = {k: v['request_id'] for k, v in routes.items()}
    ids[name] = record['identity']['request_id']
    _write(journal / '.created-routes', _json(ids))


def lifecycle(manifest, module=None):
    grants = manifest.get('allow', {})
    return ('automatic' in manifest and 'route_domains' in manifest and manifest['default'] == 'absent'
            and any('destination_retire' in ops for key, ops in grants.items() if module is None or module == key))


def _route_row(name, manifest, *, park=False, **extra):
    display = manifest.get('display', {})
    profiles = sorted(manifest['profiles'].keys() - set(manifest.get('_retired', ())))
    if not park and ('route_suffix' in manifest or 'route_domains' in manifest):
        profiles.remove(manifest['default'])
    operation = 'route_publish' if 'domains' in extra else 'route_create' if 'suffix' in extra else 'route_change'
    return dict(service=name, operation=operation,
                target=manifest['guard']['target'], label_key=display.get('label_key'),
                description_key=display.get('description_key'),
                profiles=[dict(id=p, label_key=display.get('profiles', {}).get(p)) for p in profiles], **extra)


def _routes(data):
    # Discovery never starts providers, contacts peers or reads credentials.
    try:
        _trusted(CATALOG, True)
    except FileNotFoundError:
        return []
    routes = []
    templates = data['action'] == 'host_route_templates'
    publishers = data['action'] == 'host_route_publishers'
    created = {} if templates or publishers else _created()
    for index, src in enumerate(CATALOG.iterdir()):
        _require(index < 512)
        if not _matches(NAME, src.name):
            continue
        try:
            manifest, _ = _descriptor(dict(data, service=src.name))
        except (ValueError, KeyError, TypeError, OSError, RecursionError):
            continue
        if templates:
            routes.append(_route_row(src.name, manifest, suffix=manifest['route_suffix']))
        elif publishers:
            routes.append(_route_row(src.name, manifest, domains=_effective_domains(manifest)))
        elif 'route_suffix' in manifest or 'route_domains' in manifest:
            for name, binding in created.items():
                if binding['template'] == src.name and binding['module_id'] == data['module_id']:
                    if _bound(name, binding, manifest):
                        routes.append(_route_row(name, manifest, hostname=binding['hostname'],
                                                 park=lifecycle(manifest, data['module_id'])))
        elif src.name not in created:
            routes.append(_route_row(src.name, manifest))
        _require(len(routes) <= MAX_ROUTES)
    return sorted(routes, key=lambda route: route['service'])


def _bound(name, binding, manifest):
    if os.path.lexists(CATALOG / name) or binding['target'] != manifest['guard']['target']:
        return False
    if binding['operation'] == 'route_publish':
        return 'route_domains' in manifest and _delegated(manifest, binding['hostname'])
    return 'route_suffix' in manifest and binding['hostname'] == name + '.' + manifest['route_suffix']


def valid_routes(routes, templates=False, publishers=False):
    """Validate the entire projection before releasing it across the Core boundary."""
    def label(value):
        return value is None or _matches(LABEL_KEY, value)

    if type(routes) is not list or len(routes) > MAX_ROUTES:
        return False
    services = set()
    for row in routes:
        if type(row) is not dict:
            return False
        extra = {'domains'} if publishers else {'suffix'} if templates else {'hostname'} if 'hostname' in row else set()
        expected = 'route_publish' if publishers else 'route_create' if templates else 'route_change'
        if (row.keys() != extra | {
                'service', 'operation', 'target', 'label_key', 'description_key', 'profiles'}
                or not _matches(NAME, row['service']) or row['service'] in services
                or not _matches(NAME, row['target']) or row['operation'] != expected
                or publishers and not _domains(row['domains'])
                or templates and not _matches(ROUTE_SUFFIX, row['suffix'])
                or 'hostname' in row and not valid_domain(row['hostname'])
                or not label(row['label_key']) or not label(row['description_key'])):
            return False
        services.add(row['service'])
        profiles = row['profiles']
        if (type(profiles) is not list or not (1 if extra else 2) <= len(profiles) <= 32
                or not all(type(p) is dict and p.keys() == {'id', 'label_key'}
                           and _matches(NAME, p['id']) and label(p['label_key']) for p in profiles)
                or len({p['id'] for p in profiles}) != len(profiles)):
            return False
    return True


def valid_hostname(service, hostname):
    return (type(hostname) is str and _matches(ROUTE_LABEL, service) and hostname.startswith(service + '.')
            and _matches(ROUTE_SUFFIX, hostname.partition('.')[2]))


def _inspect(data):
    service, op = data['service'], data['operation']
    created = _created() if op in CREATION + ('provider', 'route_change') else {}
    binding = created.get(service)
    if op in CREATION:
        _require(not binding and not os.path.lexists(CATALOG / service))
        _require(len(_routes(dict(data, action='host_routes', operation='provider'))) < MAX_ROUTES)
    if binding:
        _require(binding['module_id'] == data['module_id'])
    name = data.get('template') or (binding['template'] if binding else service)
    src, dest = source_path(name), STATE / name
    manifest, permitted = _descriptor(dict(data, service=name))
    if op == 'route_publish' and lifecycle(manifest):
        # A stopped hostname is still reserved. Never recreate a lost ledger.
        _require(_created(require_index=True) == created)
    if binding:
        _require(_bound(service, binding, manifest))
    if ('route_suffix' in manifest or 'route_domains' in manifest) and op in CREATION + ('provider', 'route_change'):
        _require(binding or op in CREATION)
        if binding:
            hostname = binding['hostname']
        elif op == 'route_publish':
            hostname = data['hostname']
            _require(_delegated(manifest, hostname))
        else:
            hostname = service + '.' + manifest['route_suffix']
        if not binding:
            _require(all(b['hostname'] != hostname for b in created.values()))
        _require(op == 'provider' or data['profile'] != manifest['default']
                 or op == 'route_change' and binding and lifecycle(manifest, data['module_id']))
    profiles = manifest['profiles']
    lan = manifest['scope'] == LAN_TLS
    _trusted(UNITS, True)
    _read(UNITS / _unit(name), digest=manifest['unit'])
    state, invocation = _status(name)
    binary = None
    if op == 'install':
        _require(state == 'inactive' and not os.path.lexists(dest))
        binary = _read(src / 'program', 64 * 1024 * 1024, manifest['binary'])
        old = None
        new = manifest['default']
    else:
        _trusted(dest, True)
        _require(_read(dest / 'owner') == _json([name, manifest['binary'], manifest['unit'], manifest['version']]))
        _read(dest / 'program', 64 * 1024 * 1024, manifest['binary'])
        old = {v: k for k, v in profiles.items()}[_sha(_read(dest / 'current.conf'))]
        new = data['profile'] if op in EXTERNAL + ('configure',) else old
        _require(new in profiles and (op != 'configure' or old != new))
        _require(op in SECURITY_OPS + ('security', 'configure') or state == ('inactive' if op == 'start' else 'active'))
    candidate = _candidate(src, manifest, new)
    if op not in ('stop', 'security', 'provider'):
        _check(src / 'check', manifest['check'], candidate)
    if data['action'] == 'host_apply':
        # A validator can take seconds. Never use the earlier observation to
        # interrupt a different invocation or apply a superseded provider.
        _require(_status(name) == (state, invocation) and _manifest(name) == manifest)
        _read(UNITS / _unit(name), digest=manifest['unit'])
        if old is not None:
            _read(dest / 'current.conf', digest=profiles[old])
    summary = dict(service=service, operation=op, version=manifest['version'], state=state,
                   previous=old, profile=new, config_sha256=profiles[new],
                   revision=_sha(_json([manifest, state, invocation, old])))
    if lan and op != 'security':
        _check_admin_fallback()
        if op in ('start', 'restart'):
            summary['revision'] = _lan_revision(name, manifest, state, summary['revision'])
    if op in SECURITY_OPS + ('security',):
        from components.system_runtime import managed_security
        status, revision = managed_security.inspect(name, manifest, op, state, permitted)
        if op == 'security':
            if manifest['security']['token'] and 'token_activate' in permitted:
                status['web_staging'] = 'web_stage' in permitted
            return status, manifest, _sha(_json([summary['revision'], revision])), None
        summary.update(dns_name=status['dns_name'], revision=_sha(_json([summary['revision'], revision])))
    if 'guard' in manifest and op in EXTERNAL + ('configure', 'provider'):
        from components.system_runtime import managed_access
        if 'route_suffix' in manifest or 'route_domains' in manifest:
            summary.update(template=name, hostname=hostname)
            manifest = dict(manifest, _route=dict(service=service, hostname=summary['hostname'], template=name, intent=op))
        summary = managed_access.inspect(data, summary, manifest)
    return summary, manifest, binary, candidate


def _execute(summary, manifest, binary, candidate):
    name, op = summary['service'], summary['operation']
    dest, unit = STATE / name, _unit(name)
    if op in SECURITY_OPS:
        from components.system_runtime import managed_security
        return managed_security.execute(summary, manifest)
    if op == 'install':
        staging = STATE / ('.install-' + secrets.token_hex(16))
        staging.mkdir(mode=0o755)
        _write(staging / 'program', binary, mode=0o755)
        _write(staging / 'current.conf', candidate, mode=0o644)
        _write(staging / 'owner', _json([name, manifest['binary'], manifest['unit'], manifest['version']]))
        _require(not os.path.lexists(dest))
        staging.rename(dest)
        _fsync(STATE)
    elif op == 'configure':
        active = summary['state'] == 'active'
        previous = _read(dest / 'current.conf', digest=manifest['profiles'][summary['previous']])
        _write(dest / 'previous.conf', previous)
        try:
            _write(dest / 'current.conf', candidate, mode=0o644)
            if active:
                _systemctl('reload', '--', unit)
            _require(_status(name)[0] == summary['state'])
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
            _write(dest / 'current.conf', previous, mode=0o644)
            if active:
                _systemctl('reload', '--', unit)
            _require(_status(name)[0] == summary['state'])
            if isinstance(error, subprocess.TimeoutExpired):
                return 'unconfirmed'
            return 'restored'
    else:
        if manifest['scope'] == LAN_TLS and op in ('start', 'restart'):
            prior, before = _status(name)
            revision = _sha(_json([manifest, prior, before, summary['previous']]))
            _require(_lan_revision(name, manifest, prior, revision) == summary['revision'])
        _systemctl(op, '--', unit)
        state, invocation = _status(name)
        _require(state == ('inactive' if op == 'stop' else 'active'))
        if op == 'restart' and manifest['scope'] != LAN_TLS:
            _require(invocation and _sha(_json([manifest, state, invocation, summary['previous']])) != summary['revision'])
        if manifest['scope'] == LAN_TLS and op in ('start', 'restart'):
            from components.system_runtime import managed_security
            _require(invocation and invocation != before)
            _require(_lan_revision(name, manifest, prior, revision) == summary['revision'])
            tls = manifest['security']
            keys = managed_security._folder(name)
            issuer = managed_security._pair(keys / 'issuer.pem', tls['dns_name'])
            leaf = managed_security._pair(keys / 'current.pem', tls['dns_name'], issuer)[0]
            managed_security._probe(tls, issuer[0], leaf)
            _require(_status(name) == (state, invocation))
    return 'applied'


def _admission(database, data):
    actor = data['requested_by_user_id']
    version = admin_revision(database, actor)
    with closing(sqlite3.connect(Path(database).as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
        db.set_progress_handler(lambda: 1, 10000)
        row = db.execute("""
            SELECT s.created_at, a.instance_id, a.authority_incarnation, a.authority_epoch, a.module_package_id
              FROM sessions s JOIN application_extension_installations a ON a.module_id=?
             WHERE s.id=? AND s.user_id=? AND s.is_active=1
               AND (s.expires_at IS NULL OR julianday(s.expires_at)>julianday('now'))
               AND a.enabled=1 AND a.status='active' AND a.authority_mode!='compatibility'
        """, (data['module_id'], data['session_id'], actor)).fetchone()
    _require(row is not None)
    return _sha(_json([version, row]))


def _check_subject(summary, data):
    if data['operation'] in CREATION:
        _require(summary['template'] == data['template'])
    if data['operation'] == 'route_publish':
        _require(summary['hostname'] == data['hostname'])


def handle(data, database):
    """Serialize with upgrades. Commit a durable reservation before any side effect."""
    validate_request(data)
    epoch = _admission(database, data)
    if data['action'] in CATALOG_READS and data['service'] is None:
        # A static snapshot needs no journal and must not hold up the recovery watchdog.
        routes = _routes(data)
        _require(_admission(database, data) == epoch)
        return dict(routes=routes, request_id=data['request_id'])
    identity = {k: data[k] for k in ('requested_by_user_id', 'module_id', 'service', 'operation', 'binding', 'request_id')}
    request = data['request_id']
    with release_mutation_lock():
        _trusted(STATE, True)
        if data['action'] in ('host_security', 'host_provider', 'host_routes'):
            status, *_ = _inspect(data)
            _require(_admission(database, data) == epoch)
            return dict(status, request_id=request)
        journal = STATE / '.journal'
        journal.mkdir(mode=0o700, exist_ok=True)
        _trusted(journal, True)
        if data['action'] in PUBLISHER_ACTIONS:
            from components.system_runtime import publisher_setup
            return publisher_setup.handle(data, database, epoch, journal)
        if data['action'] in DESTINATION_ACTIONS:
            from components.system_runtime import destinations
            return destinations.handle(data, database, epoch, journal)
        receipt = journal / request
        pending = journal / (data['service'] + '.plan')
        fence = journal / (data['service'] + '.pending')
        if data['action'] in ('host_prepare_credential', 'host_stage_credential'):
            from components.system_runtime import managed_security
            _require(not os.path.lexists(fence) and not os.path.lexists(journal / '.guard'))
            status, manifest, revision, _ = _inspect(dict(data, operation='security'))
            _require(status.get('web_staging') is True and not status['token_pending'])
            return managed_security.web_credential(data, manifest['version'], revision, epoch, database)
        if os.path.lexists(receipt):
            record = _object(receipt)
            _require(data['action'] != 'host_preview' and record['identity'] == identity)
            if data['action'] in ('host_apply', 'host_confirm'):
                _require(record['plan_id'] == data['plan_id'] and record['profile'] == data['profile'])
                _check_subject(record['summary'], data)
            if data['action'] == 'host_confirm':
                from components.system_runtime import managed_access
                return managed_access.confirm(journal, record, data, epoch, database)
            return record['result']
        _require(data['action'] in ('host_preview', 'host_apply') and not os.path.lexists(fence)
                 and not os.path.lexists(journal / '.guard'))
        if data['action'] == 'host_apply':
            plan = _object(pending)
            _require(plan['identity'] == identity and plan['epoch'] == epoch
                     and plan['plan_id'] == data['plan_id'] and plan['profile'] == data['profile']
                     and plan['expires_at'] - 120 <= time.time() < plan['expires_at'])
            _check_subject(plan['summary'], data)
        summary, manifest, binary, candidate = _inspect(data)
        if 'origins' in manifest and data['operation'] in ('route_change', 'route_publish'):
            from components.system_runtime import destinations
            destinations.check_target(database, manifest, data['profile'])
        _require(_admission(database, data) == epoch)
        if data['action'] == 'host_preview':
            expires = int(time.time()) + 120
            plan_id = _sha(_json([identity, summary, epoch, expires, secrets.token_hex(32)]))
            _write(pending, _json(dict(identity=identity, epoch=epoch, summary=summary, profile=data['profile'],
                                       expires_at=expires, plan_id=plan_id)))
            return dict(**summary, request_id=request, plan_id=plan_id, expires_at=expires)
        _require(summary == plan['summary'] and time.time() < plan['expires_at'])
        result = dict(request_id=request, status='unconfirmed')
        record = dict(identity=identity, plan_id=data['plan_id'], profile=data['profile'],
                      result=result, summary=summary, admitted_at=int(time.time()))
        _write(receipt, _json(record))
        _write(fence, request.encode())
        try:
            if 'target' in summary:
                from components.system_runtime import managed_access
                return managed_access.begin(journal, record, manifest, candidate, epoch)
            result['status'] = _execute(summary, manifest, binary, candidate)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return result
        _write(receipt, _json(record))
        if result['status'] != 'unconfirmed':
            fence.unlink()
            _fsync(journal)
        return result
