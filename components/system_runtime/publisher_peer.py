"""Private route sockets. Only the root post-start binder hands off a listening FD."""
import fcntl
import json
import os
from pathlib import Path
import pwd
import socket
import stat
import struct
import sys
import time

_RUN = Path('/run/3mm-managed-services')
_LIMIT = 2048
# Linux UAPI (linux/fcntl.h). Some Python builds expose memfd_create but
# omit the seal constants. Still require the kernel to enforce all four.
_ADD_SEALS = getattr(fcntl, 'F_ADD_SEALS', 1033)
_GET_SEALS = getattr(fcntl, 'F_GET_SEALS', 1034)
_SEALS = (getattr(fcntl, 'F_SEAL_SEAL', 0x01) | getattr(fcntl, 'F_SEAL_SHRINK', 0x02)
          | getattr(fcntl, 'F_SEAL_GROW', 0x04) | getattr(fcntl, 'F_SEAL_WRITE', 0x08))
_NAME = 'device-routes'


def _require(ok):
    if not ok:
        raise ValueError('invalid route peer')


def identity(conn):
    return struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[:2]


def bind(control, path, uid):
    _require(os.geteuid() == 0)
    _RUN.mkdir(mode=0o755, exist_ok=True)
    for folder in (_RUN, _RUN.parent):
        st = folder.lstat()
        _require(stat.S_ISDIR(st.st_mode) and not st.st_uid and not st.st_mode & 0o022)
    with channel() as client, channel() as listener:
        client.settimeout(3)
        for _ in range(100):
            try:
                client.connect(str(control))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(.05)
        _require(identity(client) == (int(os.environ['MAINPID']), uid))
        if os.path.lexists(path):
            st = path.lstat()
            _require(stat.S_ISSOCK(st.st_mode) and not st.st_uid)
            with channel() as old:
                old.settimeout(.3)
                try:
                    old.connect(str(path))
                except ConnectionRefusedError:
                    path.unlink()
                else:
                    raise RuntimeError('route socket in use')
        listener.bind(str(path))
        path.chmod(0o600)
        socket.send_fds(client, [b'bind'], [listener.fileno()])
        _require(client.recv(8) == b'ready' and listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN))


def channel():
    return socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)


def seal_token(fd):
    fcntl.fcntl(fd, _ADD_SEALS, _SEALS)


def _read_token(fd, token):
    info = os.fstat(fd)
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 0 and 1 <= info.st_size <= 4096)
    _require(os.readlink(f"/proc/self/fd/{fd}").startswith("/memfd:"))
    _require(fcntl.fcntl(fd, _GET_SEALS) & _SEALS == _SEALS)
    # Read once into mutable memory. The helper seals its memfd after writing.
    token.extend(bytearray(info.st_size))
    _require(os.preadv(fd, [token], 0) == info.st_size and all(33 <= c <= 126 for c in token))



def exchange(conn, role, worker):
    _require(identity(conn)[1] == 0)
    conn.settimeout(2)
    raw, fds, flags, _ = socket.recv_fds(conn, _LIMIT, 1, socket.MSG_CMSG_CLOEXEC)
    token = bytearray()
    try:
        _require(raw and not flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC))
        _require(len(fds) == int(role == 'adapter'))
        packet = json.loads(raw)
        fields = {'inspect': set(), 'apply': {'expected', 'desired'},
                  'restore': {'expected', 'desired', 'original'}, 'probe': {'digest', 'revision'}}
        method = packet['method']
        _require((method == 'probe') == (role == 'observer'))
        _require(packet.keys() == fields[method] | {'nonce', 'service', 'target', 'version',
                                                    'operation', 'method', 'request_id', 'route'})
        _require(packet['route'].keys() == {'service', 'template', 'hostname', 'intent'})
        _require(all(type(v) is str for k, v in packet.items() if k != 'route'))
        if fds:
            _read_token(fds[0], token)
            result = worker.handle(packet, token)
        else:
            result = worker.handle(packet)
        result.update(request_id=packet['request_id'], nonce=packet['nonce'], route=packet['route'])
        conn.sendall(json.dumps(result, separators=(',', ':')).encode())
    finally:
        token[:] = bytes(len(token))
        for fd in fds:
            os.close(fd)


def _receive_listener(client, path):
    # The unprivileged peer must not traverse the root binder's directory.
    # Check the kernel's socket name on the transferred descriptor instead.
    client.settimeout(3)
    _require(identity(client)[1] == 0)
    data, fds, flags, _ = socket.recv_fds(client, 16, 1)
    try:
        _require(data == b'bind' and len(fds) == 1 and not flags)
        listener = socket.fromfd(fds[0], socket.AF_UNIX, socket.SOCK_SEQPACKET)
    finally:
        for fd in fds:
            os.close(fd)
    try:
        _require(listener.getsockname() == str(path))
        listener.listen(8)
        client.sendall(b'ready')
        return listener
    except BaseException:
        listener.close()
        raise


def main(role, *args):
    _require(role in ('adapter', 'observer'))
    user = 'route3mm-' + role
    uid = pwd.getpwnam(user).pw_uid
    control = Path('/run') / user / 'bind'
    path = _RUN / (_NAME + '.' + role)
    if args == ('bind',):
        return bind(control, path, uid)
    _require(not args and os.getresuid() == (uid,) * 3 and uid > 0 and 0 not in os.getgroups())
    sys.path.insert(0, '/opt/3mm/current')
    from components.system_runtime import route_publisher as rp, publisher_setup as setup
    src = rp.host.STATE / _NAME
    cfg = json.loads((src / (role + '.json')).read_bytes())
    raw = (src / 'provider.json').read_bytes()
    _require(cfg['uid'] == uid and cfg['descriptor_sha256'] == rp.host._sha(raw))
    descriptor = json.loads(raw)
    if role == 'adapter':
        worker = rp.Adapter(setup.TABLE, _NAME, descriptor, (src / 'credential.sha').read_text())
    else:
        from components.system_runtime.publisher_edge import fetch

        def management():
            rp.host._check_admin_fallback()
            return True

        worker = rp.Observer(setup.TABLE, _NAME, descriptor, fetch, management, cfg['fingerprints'])
    with channel() as ctrl:
        ctrl.settimeout(8)
        ctrl.bind(str(control))
        ctrl.listen(1)
        client, _ = ctrl.accept()
        with client:
            listener = _receive_listener(client, path)
        control.unlink()
    with listener:
        while True:
            conn, _ = listener.accept()
            with conn:
                try:
                    exchange(conn, role, worker)
                except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    # Never replay an ambiguous write or log guest/credential data.
                    pass


if __name__ == '__main__':
    main(*sys.argv[1:])
