"""CAP30: a finite bank of fixed socket selectors, bound once by an administrator."""
import errno
import socket
from ipaddress import IPv4Address, IPv4Network

from components.system_runtime import managed_services as host

require = host._require
PRIVATE = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
# Never treat a control, mail, resolver, database or platform port as a public HTTP port.
RESERVED = {2375, 2376, 3306, 5432, 6379, 8000, 8080, 8081, 8088, 8089, 8099, 8887, 19428}


def ports(values, lan):
    require(type(values) is list and len(values) <= 32)
    for port in values:
        require(type(port) is int and (1024 <= port <= 65535 or lan and port == 80)
                and port not in RESERVED)
    require(len(set(values)) == len(values))
    return values


def health(name, key):
    return ('public-http:' + name + ':' + key + ':ready').encode()


def unavailable(name, key):
    """Distinct from readiness; only the bound listener emits this on a failed probe."""
    return ('public-http:' + name + ':' + key + ':unavailable').encode()


def slots(name, policy):
    """Compile once for nginx, transport pins, checker and both independent peers."""
    require(host._matches(host.NAME, name) and type(policy) is dict and policy.keys() - {'endpoints'} == {
        'count', 'applications', 'local_ports', 'lan_ports', 'networks'})
    count = policy['count']
    require(type(count) is int and 1 <= count <= 30 and type(policy['applications']) is bool)
    ports(policy['local_ports'], False)
    ports(policy['lan_ports'], True)
    networks = policy['networks']
    require(type(networks) is list and len(networks) <= 8 and bool(networks) == bool(policy['lan_ports']))
    for text in networks:
        require(type(text) is str)
        network = IPv4Network(text)
        require(str(network) == text and 24 <= network.prefixlen <= 30
                and any(network.subnet_of(n) for n in PRIVATE))
    if 'endpoints' in policy:
        rows = policy['endpoints']
        require(type(rows) is list and 1 <= len(rows) <= 32)
        for i, row in enumerate(rows):
            require(source(row)['kind'] != 'application' and row not in rows[:i])
            if row['kind'] == 'lan':
                require(any(n.network_address < IPv4Address(row['ip']) < n.broadcast_address
                            for n in map(IPv4Network, networks)))
        for kind in ('local', 'lan'):
            require(policy[kind + '_ports'] == sorted({r['port'] for r in rows if r['kind'] == kind}))
    return {key: dict(kind='slot', socket=f'/run/3mm-destinations/{name}/{key}.sock',
                      health=host._sha(health(name, key)))
            for key in (f'auto-{i}' for i in range(1, count + 1))}


def source(value):
    require(type(value) is dict)
    kind = value.get('kind')
    if kind == 'application':
        require(value.keys() == {'kind', 'module', 'package', 'path'}
                and host._matches(r'[a-z0-9][a-z0-9.-]{1,159}', value['module'])
                and type(value['package']) is int and 0 < value['package'] < 2**53
                and host._matches(r'/(?:[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*)?', value['path'])
                and len(value['path']) <= 180 and not value['path'].startswith('/__3mm_component__'))
    else:
        require(kind in ('local', 'lan') and value.keys() == (
            {'kind', 'port'} if kind == 'local' else {'kind', 'ip', 'port'}))
        ports([value['port']], kind == 'lan')
        if kind == 'lan':
            require(type(value['ip']) is str)
            ip = IPv4Address(value['ip'])
            require(str(ip) == value['ip'] and any(ip in n for n in PRIVATE))
    return value


def check(policy, value, *, enabled=None):
    kind = source(value)['kind']
    if kind == 'application':
        require(policy['applications'])
    else:
        if 'endpoints' in policy:
            require(value in policy['endpoints'] and enabled is not None and value in enabled)
        require(value['port'] in policy[kind + '_ports'])
        if kind == 'lan':
            ip = IPv4Address(value['ip'])
            require(any(n.network_address < ip < n.broadcast_address
                        for n in map(IPv4Network, policy['networks'])))
            # Linux refuses to bind nonlocal addresses. No connection or discovery.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                try:
                    probe.bind((str(ip), 0))
                except OSError as exc:
                    require(exc.errno == errno.EADDRNOTAVAIL)
                else:
                    raise ValueError('local device forbidden')


def file(name):
    require(host._matches(host.NAME, name))
    directory = host.STATE / '.destinations' / name
    for folder in (host.STATE, directory.parent, directory):
        host._trusted(folder, True)
    require(not directory.stat().st_mode & 0o007)
    return directory / 'bindings.json'


def bindings(name):
    path = file(name)
    # Missing state is not a new bank: reusing an existing selector could
    # silently redirect a route which is already public.
    rows = host._object(path)
    require(type(rows) is dict and len(rows) <= 30)
    return rows


def retired(item):
    if 'retired' not in item:
        return False
    receipt = item['retired']
    require(type(receipt) is dict and receipt.keys() == {'actor', 'request_id', 'at'}
            and host._matches(r'[a-f0-9]{32}', receipt['request_id'])
            and all(type(receipt[k]) is int and receipt[k] > 0 for k in ('actor', 'at')))
    return True


def available(manifest, rows):
    used = {r['origin'] for r in rows.values()}
    return next((k for k, v in sorted(manifest['origins'].items())
                 if v['kind'] == 'slot' and k not in used), None)


def listener_unit(name, policy, edge_uid, socket_group):
    """Render offline for a dedicated publisher. Never install from the HTTP helper."""
    slots(name, policy)
    require(type(edge_uid) is int and 0 < edge_uid < 2**32 - 1
            and host._matches(r'[a-z_][a-z0-9_-]{0,30}', socket_group) and socket_group != 'root')
    networks = list(policy['networks'])
    if 'endpoints' in policy:
        networks = sorted({row['ip'] + '/32' for row in policy['endpoints'] if row['kind'] == 'lan'})
    if policy['local_ports']:
        networks.append('127.0.0.1/32')
    network = 'IPAddressAllow=' + ' '.join(networks) if networks else 'PrivateNetwork=true'
    return f"""[Unit]
Description=Isolated HTTP destination pool for {name}
After=3mm-platform-runtime.service
Conflicts=3mm-setup.service

[Service]
User=3mm-public
Group={socket_group}
SupplementaryGroups=3mm-public
RuntimeDirectory=3mm-destinations/{name}
RuntimeDirectoryMode=0750
WorkingDirectory=/opt/3mm/current
ExecStart=/opt/3mm/current/.venv/bin/python -EBs -m components.system_runtime.destination_listener {name} --edge-uid {edge_uid}
Restart=on-failure
RestartSec=3
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectSystem=strict
ProtectHome=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
CapabilityBoundingSet=
RestrictNamespaces=true
RestrictSUIDSGID=true
RestrictAddressFamilies=AF_UNIX AF_INET
IPAddressDeny=any
{network}
InaccessiblePaths=-/var/lib/3mm -/etc/3mm/3mm.env -/var/lib/3mm-managed-services/.journal
MemoryMax=128M
TasksMax=64
LimitNOFILE=192

[Install]
WantedBy=multi-user.target
""".encode()
