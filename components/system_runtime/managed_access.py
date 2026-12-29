"""Bounded local peers and recovery for opt-in guarded changes. No provider SDK."""
import array
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import stat
import struct
import subprocess
import threading
import time

from components.system_runtime import managed_services as host
from deployment.component_store import _write, _fsync

require = host._require
RUN = Path('/run/3mm-managed-services')
WINDOW = 90
FIRST_READY_WAIT = 5
_generation = secrets.token_hex(16)
_worker = None
FAILURES = (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, RuntimeError)


def policy(manifest):
    p = manifest.get('guard')
    require(type(p) is dict and p.keys() - {'isolated_first_connect'} == {
                'operation', 'target', 'adapter_uid', 'observer_uid'}
            and host._matches(host.NAME, p['target'])
            and p['operation'] in host.GUARD_OPERATIONS + ('configure',)
            and type(p['observer_uid']) is int and 0 < p['observer_uid'] < 2**31)
    if p['operation'] == 'configure':
        require(p['adapter_uid'] is None)
    else:
        require(type(p['adapter_uid']) is int and 0 < p['adapter_uid'] < 2**31
                and p['adapter_uid'] != p['observer_uid']
                and manifest['security']['token'] is True)
    if 'isolated_first_connect' in p:
        # Root attests to a dedicated, unrouted target and pins its virgin
        # adapter revision. An inactive process or a missing probe is not proof.
        require(p['operation'] == 'tunnel_connect' and manifest['scope'] == 'isolated-local-v1'
                and host._matches(host.HASH, p['isolated_first_connect'])
                and manifest['security']['dns_name'] is None and manifest['security']['port'] is None
                and type(manifest['profiles']) is dict and len(manifest['profiles']) == 2)
    return p


def _credential(name):
    from components.system_runtime import managed_security as vault
    folder = vault._folder(name)
    record = vault._tokens(folder)
    require(record['active'] is not None)
    return folder, record['active']


def _send_token(conn, name, packet):
    # Anonymous, read-only descriptor, never a JSON, argv, environment or disk field.
    from components.system_runtime.publisher_peer import seal_token
    from components.system_runtime import managed_security as vault
    folder, sealed = _credential(name)
    token = vault.Fernet(vault._private(folder / 'seal.key')).decrypt(sealed.encode()).split(b'\0', 2)[2]
    fd = os.memfd_create('credential', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        require(os.write(fd, token) == len(token))
        os.lseek(fd, 0, os.SEEK_SET)
        seal_token(fd)
        require(conn.sendmsg([packet], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [fd]))]) == len(packet))
    finally:
        os.close(fd)


def _exchange(name, manifest, role, payload):
    """One bounded packet each way. Peer UIDs are dedicated, independently provisioned."""
    from backend.applications.authority.context import _unique_object
    p = policy(manifest)
    if '_route' in manifest:
        route = manifest['_route']
        require(name == route['service'])
        name = route['template']
        payload = dict(payload, route=route)
    host._trusted(RUN, True)
    path = RUN / (name + '.' + role)
    require(stat.S_ISSOCK(path.lstat().st_mode))
    nonce = secrets.token_hex(32)
    packet = host._json(dict(payload, nonce=nonce, service=name, target=p['target'],
                             version=manifest['version'], operation=p['operation']))
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as conn:
        conn.settimeout(2)
        conn.connect(str(path))
        _, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        require(uid == p[role + '_uid'])
        if role == 'adapter':
            _send_token(conn, name, packet)
        else:
            conn.sendall(packet)
            if '_route' in manifest:
                conn.settimeout(host.ROUTE_PROOF_SECONDS)
        raw = conn.recv(2049)
    require(0 < len(raw) <= 2048)
    try:
        answer = json.loads(raw, object_pairs_hook=_unique_object)
    except RecursionError:
        raise ValueError('invalid peer reply') from None
    require(type(answer) is dict and answer.pop('nonce', None) == nonce
            and answer.pop('request_id', None) == payload['request_id'])
    if '_route' in manifest:
        require(answer.pop('route', None) == manifest['_route'])
    return answer


def _remote(name, manifest, request, method='inspect', **fields):
    reply = _exchange(name, manifest, 'adapter', dict(method=method, request_id=request, **fields))
    require(reply.keys() == {'digest', 'revision', 'ready', 'outcome'}
            and host._matches(host.HASH, reply['revision']) and type(reply['ready']) is bool
            and reply['digest'] in manifest['profiles'].values()
            and reply['outcome'] in ('original', 'changed', 'restored', 'unknown'))
    return reply


def _proof(name, manifest, request, digest, revision, *, current=False):
    answer = _exchange(name, manifest, 'observer', dict(method='probe', request_id=request,
                                                        digest=digest, revision=revision))
    # A bound listener can prove the current selector without claiming its
    # upstream works. Never accept this as proof of a newly selected target.
    offline = 'unavailable' in answer
    if offline:
        require(current and answer.pop('unavailable') is True
                and manifest.get('_route', {}).get('intent') in ('provider', 'route_change')
                and any(host._sha(host._json(manifest['origins'][key])) == digest
                        for key in manifest.get('_sources', {})))
    require(answer.keys() == {'digest', 'revision', 'independent', 'management', 'allowed', 'denied', 'tls'}
            and answer['revision'] == revision and answer['digest'] == digest
            and answer['allowed'] is (not offline)
            and all(answer[k] is True for k in ('independent', 'management', 'denied', 'tls')))


def _local(name):
    return host._sha(host._read(host.STATE / name / 'current.conf'))


def _view(name, manifest, request):
    if policy(manifest)['operation'] == 'configure':
        digest = _local(name)
        return dict(digest=digest, revision=digest, ready=host._status(name)[0] == 'active')
    return _remote(name, manifest, request)


def _first_marker(name):
    return host.STATE / '.journal' / (name + '.first-connect')


def _isolated(summary, manifest):
    return (summary['operation'] == 'tunnel_connect'
            and policy(manifest).get('isolated_first_connect') == summary['source_revision']
            and summary['previous'] == manifest['default'] != summary['profile']
            and not os.path.lexists(_first_marker(summary['service'])))


def inspect(data, summary, manifest):
    p = policy(manifest)
    name, op, request = data['service'], data['operation'], data['request_id']
    require((op in (p['operation'], 'provider') or op in host.CREATION and '_route' in manifest)
            and summary['state'] == 'active')
    view = _view(name, manifest, request)
    previous = {v: k for k, v in manifest['profiles'].items()}[view['digest']]
    if '_route' in manifest:
        require((previous == manifest['default']) == (op in host.CREATION)
                or op in ('provider', 'route_change') and host.lifecycle(manifest, data['module_id']))
        if op != 'provider':
            require(view['ready'])
    if op == 'provider':
        result = dict(target=p['target'], profile=previous, ready=view['ready'], revision=view['revision'])
        if data['action'] == 'host_routes':
            try:
                _proof(name, manifest, request, view['digest'], view['revision'], current=True)
            except FAILURES:
                result['observer_ready'] = False
            else:
                result['observer_ready'] = True
        return result
    require(_worker is not None and _worker.is_alive() and summary['config_sha256'] != view['digest'])
    if op in host.EXTERNAL:
        require(view['outcome'] == 'original')
    summary.update(previous=previous, target=p['target'], source_revision=view['revision'])
    first = _isolated(summary, manifest)
    if first:
        require(view['ready'] and _local(name) == view['digest'])
    else:
        _proof(name, manifest, request, view['digest'], view['revision'], current=op == 'route_change')
    credential = host._sha(_credential(summary.get('template', name))[1].encode()) if op in host.EXTERNAL else None
    summary['revision'] = host._sha(host._json([summary['revision'], view, credential, first]))
    return summary


def _verify(record, before=False, starting=False):
    summary, manifest = record['summary'], record['manifest']
    name, req = summary['service'], record['identity']['request_id']
    digest = manifest['profiles'][summary['previous']] if before else summary['config_sha256']
    first = record.get('isolated_first') is True
    until = time.monotonic() + FIRST_READY_WAIT
    while True:
        view = _view(name, manifest, req)
        require(view['digest'] == digest)
        if '_route' in manifest:
            require(view['ready'])
        if summary['operation'] in host.EXTERNAL:
            require(view['outcome'] in (('restored', 'original') if before else ('changed',)))
        if not before:
            require(view['revision'] == record['result_revision'])
        if view['ready'] or before:
            break
        # A new connector may still be negotiating its first link. Re-read
        # the same revision only, never re-dispatch or mask subsequent loss.
        require(first and starting and _valid(record) and time.monotonic() < until)
        time.sleep(0.25)
    if first:
        require(view['ready'] and host._read(_first_marker(name)) == req.encode()
                and host._status(name)[0] == 'active')
    else:
        _proof(name, manifest, req, digest, view['revision'], current=before)


def _valid(record):
    now = time.time()
    return (record['generation'] == _generation and record['admitted_at'] <= now < record['deadline']
            and time.clock_gettime(time.CLOCK_BOOTTIME) < record['boot_deadline'])


def _finish(journal, record, status):
    req = record['identity']['request_id']
    record['result'] = dict(status=status, request_id=req)
    _write(journal / req, host._json(record))
    if status != 'unconfirmed':
        (journal / (record['summary']['service'] + '.pending')).unlink(missing_ok=True)
        _fsync(journal)
    (journal / '.guard').unlink(missing_ok=True)
    _fsync(journal)
    return record['result']


def _pinned(record):
    name, manifest = record['summary']['service'], record['manifest']
    if '_route' in manifest:
        if 'domain_registry' in manifest:
            require(host._delegated(manifest, manifest['_route']['hostname']))
        name = manifest['_route']['template']
        manifest = {k: v for k, v in manifest.items() if k != '_route'}
    host._trusted(host.CATALOG, True)
    host._trusted(host.CATALOG / name, True)
    host._trusted(host.STATE / name, True)
    host._trusted(host.UNITS, True)
    require(host._manifest(name) == manifest)
    host._read(host.UNITS / host._unit(name), digest=manifest['unit'])
    host._read(host.STATE / name / 'program', 64 * 1024 * 1024, manifest['binary'])
    if record['summary']['operation'] in host.EXTERNAL:
        require(record['credential'] == host._sha(_credential(name)[1].encode()))


def _restore(journal, record, *, phase):
    summary, manifest = record['summary'], record['manifest']
    name, req = summary['service'], record['identity']['request_id']
    if '_route' in manifest:
        logging.getLogger(__name__).warning(
            'Route recovery request=%s phase=%s', req, phase)
    old = manifest['profiles'][summary['previous']]
    try:
        _pinned(record)
        if summary['operation'] == 'configure':
            dest = host.STATE / name
            require(_local(name) in (old, summary['config_sha256']))
            _write(dest / 'current.conf', host._read(dest / 'previous.conf', digest=old), mode=0o644)
            require(host._status(name)[0] == 'active')
            host._systemctl('reload', '--', host._unit(name))
        else:
            state = _view(name, manifest, req)
            if state['outcome'] == 'changed':
                require(state['digest'] == summary['config_sha256'] and not record.get('compensating')
                        and state['revision'] == record.get('result_revision', state['revision']))
                record['compensating'] = True
                _write(journal / req, host._json(record))
                _remote(name, manifest, req, 'restore', expected=state['revision'], desired=old,
                        original=summary['source_revision'])
            else:
                require(state['outcome'] in ('original', 'restored') and state['digest'] == old)
        _verify(record, before=True)
    except FAILURES:
        return _finish(journal, record, 'unconfirmed')
    return _finish(journal, record, 'restored')


def begin(journal, record, manifest, candidate, epoch):
    summary = record['summary']
    name, req = summary['service'], record['identity']['request_id']
    record.update(manifest=manifest, epoch=epoch, generation=_generation,
                  deadline=record['admitted_at'] + WINDOW,
                  boot_deadline=time.clock_gettime(time.CLOCK_BOOTTIME) + WINDOW)
    if summary['operation'] == 'configure':
        dest = host.STATE / name
        previous = host._read(dest / 'current.conf', digest=manifest['profiles'][summary['previous']])
        _write(dest / 'previous.conf', previous)
    else:
        record['credential'] = host._sha(_credential(summary.get('template', name))[1].encode())
        if _isolated(summary, manifest):
            # Consume once under the same release lock as inspection, before
            # dispatch. Even a rollback cannot make an old tunnel new again.
            _write(_first_marker(name), req.encode())
            record['isolated_first'] = True
    require(len(host._json(record)) < 60000 and not os.path.lexists(journal / '.guard'))
    _write(journal / req, host._json(record))
    _write(journal / '.guard', req.encode())
    try:
        if summary['operation'] == 'configure':
            _write(dest / 'current.conf', candidate, mode=0o644)
            host._systemctl('reload', '--', host._unit(name))
            record['result_revision'] = summary['config_sha256']
        else:
            reply = _remote(name, manifest, req, 'apply', expected=summary['source_revision'],
                            desired=summary['config_sha256'])
            require(reply['outcome'] == 'changed' and reply['digest'] == summary['config_sha256'])
            record['result_revision'] = reply['revision']
        _verify(record, starting=True)
        require(_valid(record))
    except FAILURES:
        return _restore(journal, record, phase='apply')
    record['result'] = dict(status='pending', request_id=req, deadline=record['deadline'])
    _write(journal / req, host._json(record))
    return record['result']


def confirm(journal, record, data, epoch, database):
    require(record['result']['status'] == 'pending' and record['epoch'] == epoch
            and host._read(journal / '.guard') == data['request_id'].encode())
    try:
        require(_valid(record))
        _pinned(record)
        _verify(record)
        if 'origins' in record['manifest'] and record['summary']['operation'] in ('route_change', 'route_publish'):
            from components.system_runtime import destinations
            destinations.check_target(database, record['manifest'], record['summary']['profile'])
        require(_valid(record) and host._admission(database, data) == epoch)
        if record['summary']['operation'] in host.CREATION:
            host.register_route(journal, record)
            require(_valid(record))
    except FAILURES:
        return _restore(journal, record, phase='confirm')
    return _finish(journal, record, 'applied')


def poll():
    journal = host.STATE / '.journal'
    marker = journal / '.guard'
    if not os.path.lexists(marker):
        return
    with host.release_mutation_lock():
        host._trusted(host.STATE, True)
        host._trusted(journal, True)
        req = host._read(marker).decode('ascii')
        require(host._matches(r'[0-9a-f]{32}', req))
        record = host._object(journal / req)
        require(record['identity']['request_id'] == req)
        if record['result']['status'] in ('applied', 'restored'):
            _finish(journal, record, record['result']['status'])
            return
        try:
            require(_valid(record) and record['result']['status'] == 'pending')
            _pinned(record)
            _verify(record)
        except FAILURES:
            _restore(journal, record, phase='watchdog')


def start_watchdog():
    global _worker
    if _worker and _worker.is_alive():
        return

    def watch():
        while True:
            try:
                poll()
            except FAILURES:
                # A concurrent installer owns the non-blocking lock, or state
                # is unreadable. Never clear an unresolved fence on error.
                pass
            time.sleep(3)

    _worker = threading.Thread(target=watch, name='managed-access-recovery', daemon=True)
    _worker.start()
