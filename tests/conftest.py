"""Guards for every test: no network and no real data folder."""

from __future__ import annotations

import socket

import pytest

CONNECT, RESOLVE = socket.socket.connect, socket.getaddrinfo


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path_factory):
    """A test that reaches for a site fails, and the default ``data`` folder (relative
    to where the command runs) is never the one of a person's own searches."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))


@pytest.fixture
def loopback(_isolated, monkeypatch):
    """Lets the test talk to a server it opened on this computer, and to nothing else."""

    def connect(self, address):
        assert address[0] == "127.0.0.1", "a test tried to use the network"
        return CONNECT(self, address)

    def resolve(host, *args, **kwargs):
        assert host == "127.0.0.1", "a test tried to use the network"
        return RESOLVE(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
