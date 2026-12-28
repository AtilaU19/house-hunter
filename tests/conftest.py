"""Guards for every test: no network and no real data folder."""

from __future__ import annotations

import socket

import pytest


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path_factory):
    """A test that reaches for a site fails, and the default ``data`` folder (relative
    to where the command runs) is never the one of a person's own searches."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
