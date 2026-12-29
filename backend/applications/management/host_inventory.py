"""Read-only local Linux observations. No application-controlled probe arguments."""
from datetime import UTC, datetime
from hashlib import sha256
from ipaddress import ip_address
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import BoundedSemaphore

from backend.config import PROJECT_ROOT

_PROFILE = PROJECT_ROOT / 'config_templates' / 'host_inventory.json'
_LOCK = BoundedSemaphore(1)
_MAX_LISTENERS = 256


def _profile():
    try:
        with _PROFILE.open('rb') as stream:
            raw = stream.read(4097)
        data = json.loads(raw) if len(raw) <= 4096 else None
        if (isinstance(data, dict) and 0 < len(data) <= 16
                and all(re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,62}', name)
                        and (pkg is None or isinstance(pkg, str)
                             and re.fullmatch(r'[a-z0-9][a-z0-9+.-]{0,62}', pkg))
                        for name, pkg in data.items())):
            return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _query(args, codes=(0,)):
    try:
        result = subprocess.run(args, timeout=1.5, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'})
        if result.returncode in codes and len(result.stdout) <= 16384:
            return result.stdout.decode('ascii').strip()
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        pass
    return ''


def _services(profile):
    units = [name + '.service' for name in profile]
    states = {}
    raw = _query(['/usr/bin/systemctl', '--system', '--no-pager', 'show',
                  '--property=Id,LoadState,ActiveState,UnitFileState', '--', *units])
    for block in raw.split('\n\n'):
        fields = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        unit = fields.get('Id')
        if unit not in units:
            continue
        load = fields.get('LoadState')
        state = fields.get('ActiveState')
        if load == 'not-found' and state == 'inactive':
            states[unit] = ('not_found', None)
        elif load in ('loaded', 'masked') and state in (
                'active', 'inactive', 'activating', 'deactivating', 'reloading', 'failed'):
            mode = fields.get('UnitFileState')
            states[unit] = (state, mode if mode in (
                'enabled', 'disabled', 'static', 'masked', 'enabled-runtime', 'masked-runtime') else None)

    packages = sorted(set(filter(None, profile.values())))
    versions = {}
    if packages:
        # Exit 1 may mean only some of the specified packages were found.
        raw = _query(['/usr/bin/dpkg-query', '-W', r'-f=${Package}\t${db:Status-Status}\t${Version}\n',
                      '--', *packages], codes=(0, 1))
        for line in raw.splitlines():
            parts = line.split('\t')
            if (len(parts) == 3 and parts[0] in packages and parts[1] == 'installed'
                    and re.fullmatch(r'[0-9][a-zA-Z0-9+.:~_-]{0,95}', parts[2])):
                versions[parts[0]] = parts[2]
    rows = []
    for name, package in sorted(profile.items()):
        state, startup = states.get(name + '.service', ('unknown', None))
        rows.append(dict(id=name, state=state, startup=startup, package_version=versions.get(package),
                         ownership='unknown'))
    return rows


def _listeners(path, size, wanted):
    with path.open('rb') as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or not raw.endswith(b'\n'):
        raise ValueError
    lines = raw.decode('ascii').splitlines()
    if lines[0].split()[:4] not in (['sl', 'local_address', 'rem_address', 'st'],
                                  ['sl', 'local_address', 'remote_address', 'st']):
        raise ValueError
    for line in lines[1:]:
        cols = line.split()
        if len(cols) < 4 or not re.fullmatch(r'[0-9A-F]{2}', cols[3]):
            raise ValueError
        if cols[3] != wanted:
            continue
        addr, port = cols[1].split(':')
        if not re.fullmatch('[0-9A-F]{%d}' % (size * 2), addr) or not re.fullmatch('[0-9A-F]{4}', port):
            raise ValueError
        packed = b''.join(int(addr[i:i+8], 16).to_bytes(4, sys.byteorder) for i in range(0, len(addr), 8))
        address = ip_address(packed)
        scope = 'any' if address.is_unspecified else 'loopback' if address.is_loopback else 'interface'
        if not int(port, 16):
            raise ValueError
        yield int(port, 16), scope


def _ports(root):
    found, incomplete = set(), []
    for table in ('tcp', 'tcp6', 'udp', 'udp6'):
        try:
            for port, scope in _listeners(root / table, 16 if table.endswith('6') else 4,
                                          '0A' if table.startswith('tcp') else '07'):
                found.add((table, port, scope))
                if len(found) > _MAX_LISTENERS:
                    raise ValueError
        except (OSError, ValueError):
            incomplete.append(table)
    return [dict(transport=t, port=p, scope=s) for t, p, s in sorted(found)[:_MAX_LISTENERS]], incomplete


def observe():
    profile = _profile()
    if not profile or not _LOCK.acquire(blocking=False):
        return None
    try:
        observed = datetime.now(UTC).isoformat()
        services = _services(profile)
        listeners, incomplete = _ports(Path('/proc/net'))
        data = dict(services=services, listeners=listeners, incomplete_tables=incomplete)
        digest = sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        return dict(schema_version=1, observed_at=observed, revision=digest, **data)
    finally:
        _LOCK.release()
