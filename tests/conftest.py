"""Test setup shared by every test.

The network guard makes any connection outside loopback fail, so no test can
quietly reach the internet. The demo must work offline; this proves the tests do.

The poller records any error on one feed and moves on, so a blocked connection
could be caught and turned into a FETCH_FAILED row. Every blocked attempt is
therefore also remembered, and the test fails at teardown if there was one.
"""

import ipaddress
import socket

import pytest

_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_real_getaddrinfo = socket.getaddrinfo


class NetworkBlocked(RuntimeError):
    pass


def _is_loopback(host):
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


_blocked = []


def _block(what):
    _blocked.append(what)
    raise NetworkBlocked(f"test tried to {what}")


def _check(address):
    # AF_UNIX sockets pass a path string; those never leave the machine.
    if isinstance(address, tuple) and not _is_loopback(address[0]):
        _block(f"connect to {address[0]}")


def _guarded_connect(self, address):
    _check(address)
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):
    _check(address)
    return _real_connect_ex(self, address)


def _guarded_getaddrinfo(host, *args, **kwargs):
    if host is not None and not _is_loopback(host if isinstance(host, str) else host.decode()):
        _block(f"resolve {host}")
    return _real_getaddrinfo(host, *args, **kwargs)


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", _guarded_getaddrinfo)
    _blocked.clear()
    yield
    assert not _blocked, f"network access was blocked, even if the code caught it: {_blocked}"
