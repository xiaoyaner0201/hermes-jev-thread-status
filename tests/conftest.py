"""Tests may open loopback peers only; never a real external model or bot socket."""
import socket
import pytest


@pytest.fixture
def setup(tmp_path):
    from thread_status.store import Store
    from thread_status.closure import Enrollment
    from test_consumer_closure import SyntheticDiscord
    store = Store(tmp_path / 'state.db')
    yield store, SyntheticDiscord(), Enrollment('123', 'g', 'p', 'task-1', 'task', False)
    store.close()


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch):
    connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo
    def allowed(address):
        if isinstance(address, tuple) and address[0] not in ('127.0.0.1', '::1', 'localhost'):
            raise AssertionError('Test forbids external network')
    def guarded_connect(self, address):
        allowed(address)
        return connect(self, address)
    def guarded_connect_ex(self, address):
        allowed(address)
        return connect_ex(self, address)
    def guarded_dns(host, *args, **kwargs):
        if host not in ('127.0.0.1', '::1', 'localhost', None):
            raise AssertionError('Test forbids external DNS')
        return getaddrinfo(host, *args, **kwargs)
    monkeypatch.setattr(socket.socket, 'connect', guarded_connect)
    monkeypatch.setattr(socket.socket, 'connect_ex', guarded_connect_ex)
    monkeypatch.setattr(socket, 'getaddrinfo', guarded_dns)
