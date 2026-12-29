"""Local read projection, incomplete probes and listener changes."""
import json
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from backend.applications.management import host_inventory as host


def test_profile_is_closed_and_an_absent_or_invalid_profile_never_runs_a_probe(tmp_path, monkeypatch):
    profile = tmp_path / 'profile.json'
    monkeypatch.setattr(host, '_PROFILE', profile)
    monkeypatch.setattr(host, '_query', lambda *a, **k: pytest.fail('Unsafe query'))
    assert host.observe() is None
    for value in ({}, {'a': '-W'}, {'a*': 'valid'}, {'../system': None}, {'a': ['pkg']},
                  {str(i): None for i in range(17)}):
        profile.write_text(json.dumps(value))
        assert host.observe() is None


def test_project_only_known_states_and_installed_package_versions(monkeypatch):
    def probe(args, **kw):
        assert kw['timeout'] == 1.5 and kw['stdin'] == subprocess.DEVNULL and not kw.get('shell')
        if args[0] == '/usr/bin/systemctl':
            assert args[-3:] == ['one.service', 'two.service', 'three.service']
            return subprocess.CompletedProcess(args, 0,
                b'Id=one.service\nLoadState=loaded\nActiveState=active\nUnitFileState=enabled\nPrivate=secret\n\n'
                b'Id=two.service\nLoadState=not-found\nActiveState=inactive\n\n'
                b'Id=another.service\nLoadState=loaded\nActiveState=active\n')
        assert args[0] == '/usr/bin/dpkg-query' and args[-3:] == ['--', 'first', 'second']
        return subprocess.CompletedProcess(args, 1, b'first\tinstalled\t2:1.0~rc-1\nsecond\tconfig-files\t9.1\n')

    monkeypatch.setattr(host.subprocess, 'run', probe)
    result = host._services({'one': 'first', 'two': 'second', 'three': None})
    assert result[0] == dict(id='one', state='active', startup='enabled', package_version='2:1.0~rc-1', ownership='unknown')
    assert result[1]['state'] == 'unknown'
    assert result[2]['state'] == 'not_found' and result[2]['package_version'] is None
    assert 'secret' not in str(result) and 'another' not in str(result)


def test_partial_failure_is_not_an_empty_success(tmp_path, monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired('private', 1.5)
    monkeypatch.setattr(host.subprocess, 'run', timeout)
    assert host._services({'example': 'server'}) == [
        dict(id='example', state='unknown', startup=None, package_version=None, ownership='unknown')]
    (tmp_path / 'tcp').write_bytes(b'sl local_address rem_address st\n0: 00000000:0050 00000000:0000 01\n')
    (tmp_path / 'tcp6').write_bytes(b'invalid\n')
    (tmp_path / 'udp6').write_bytes(b' ' * (1024 * 1024 + 1))
    assert host._ports(tmp_path) == ([], ['tcp6', 'udp', 'udp6'])


def test_snapshot_revision_is_content_based_and_busy_is_not_cached(monkeypatch):
    monkeypatch.setattr(host, '_services', lambda profile: [])
    monkeypatch.setattr(host, '_ports', lambda root: ([], []))
    first = host.observe()
    assert first['revision'] == host.observe()['revision']
    with host._LOCK:
        assert host.observe() is None
    monkeypatch.setattr(host, '_ports', lambda root: ([], ['tcp']))
    assert first['revision'] != host.observe()['revision']


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux network namespace')
def test_real_local_listener_without_addresses_or_connected_sockets():
    with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
        tcp.bind(('127.0.0.1', 0))
        udp.bind(('127.0.0.1', 0))
        tcp.listen()
        rows, incomplete = host._ports(Path('/proc/net'))
        assert 'tcp' not in incomplete and 'udp' not in incomplete
        assert dict(transport='tcp', port=tcp.getsockname()[1], scope='loopback') in rows
        assert dict(transport='udp', port=udp.getsockname()[1], scope='loopback') in rows
        assert '127.0.0.1' not in str(rows)


def test_listener_limit_cannot_silently_hide_a_port(tmp_path):
    header = 'sl local_address rem_address st\n'
    for table in ('tcp6', 'udp', 'udp6'):
        (tmp_path / table).write_text(header)
    (tmp_path / 'tcp').write_text(header + ''.join(
        f'{port}: 00000000:{port:04X} 00000000:0000 0A\n' for port in range(1, 258)))
    rows, incomplete = host._ports(tmp_path)
    assert len(rows) == 256 and incomplete == ['tcp']
