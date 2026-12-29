"""Exercise the local publisher transport without root or installed services."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux service and memfd protocol')


def test_units(tmp_path):
    from components.system_runtime.publisher_setup import UNITS
    if not shutil.which('systemd-analyze'):
        pytest.skip('no systemd verifier')
    units = []
    for name in UNITS:
        unit = tmp_path / name
        source = (Path('deployment/systemd') / name).read_text()
        assert 'After=3mm-core.service' in source and 'PartOf=3mm-core.service' in source
        assert 'ConditionPathExists=' in source and 'NoNewPrivileges=true' in source
        unit.write_text(source.replace('/opt/3mm/current/.venv/bin/python', sys.executable))
        units.append(unit)
    subprocess.run(['systemd-analyze', 'verify', '--man=no', '--generators=no', *units], check=True)


@pytest.mark.skipif(getattr(os, 'geteuid', lambda: 0)() == 0, reason='Needs unprivileged directory denial')
def test_listener_handoff_without_directory_access(tmp_path, monkeypatch):
    from components.system_runtime import publisher_peer as peer

    folder = tmp_path / 'run'
    folder.mkdir()
    path = folder / 'sample.adapter'
    # Simulate the authenticated root sender; use real socket and directory permissions.
    monkeypatch.setattr(peer, 'identity', lambda conn: (1, 0))
    sender, receiver = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with sender, receiver, peer.channel() as bound:
        sender.settimeout(2)
        bound.bind(str(path))
        path.chmod(0o600)
        folder.chmod(0o000)
        try:
            with pytest.raises(PermissionError):
                path.lstat()
            socket.send_fds(sender, [b'bind'], [bound.fileno()])
            with pytest.raises(ValueError):
                peer._receive_listener(receiver, path.with_suffix('.observer'))
            socket.send_fds(sender, [b'bind'], [bound.fileno()])
            with peer._receive_listener(receiver, path) as listener:
                assert sender.recv(8) == b'ready'
                assert listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        finally:
            folder.chmod(0o700)


@pytest.mark.parametrize('missing', [1, 2, 4, 8])
def test_incomplete_linux_seals_refused_before_read(missing):
    import fcntl
    from components.system_runtime import publisher_peer as peer

    token = bytearray()
    with os.fdopen(os.memfd_create('fixture', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING), 'wb', buffering=0) as stream:
        stream.write(b'fixture')
        # Independent Linux ABI values: do not mirror the peer's chosen mask.
        fcntl.fcntl(stream.fileno(), 1033, 0x0f ^ missing)
        with pytest.raises(ValueError):
            peer._read_token(stream.fileno(), token)
        assert not token


def test_sealed_peer_transport(tmp_path, monkeypatch):
    from components.system_runtime import managed_services as host, managed_access as access
    from components.system_runtime import managed_security as vault, publisher_peer as peer
    monkeypatch.setattr(host, 'STATE', tmp_path)
    (tmp_path / 'sample').mkdir()
    sec = vault._folder('sample', True)
    vault._stage(sec, b'local-fixture')
    monkeypatch.setattr(access, '_credential', lambda name: (sec, vault._tokens(sec)['pending']))
    packet = host._json(dict(nonce='1'*64, service='sample', target='edge', version='1',
        operation='route_change', method='inspect', request_id='2'*32,
        route=dict(service='front', template='sample', hostname='app.example.org', intent='route_publish')))
    class Sink:
        def handle(self, body, token):
            assert token == b'local-fixture'
            return dict(ready=True)

    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with a, b:
        if os.getuid() != 0:
            with pytest.raises(ValueError):
                peer.exchange(b, 'adapter', Sink())
        monkeypatch.setattr(peer, 'identity', lambda conn: (1, 0))
        a.sendall(packet)
        with pytest.raises(ValueError):
            peer.exchange(b, 'adapter', Sink())
        access._send_token(a, 'sample', packet)
        peer.exchange(b, 'adapter', Sink())
        assert json.loads(a.recv(2048))['ready']
