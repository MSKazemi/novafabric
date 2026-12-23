"""The socket path observer keeps counting after its memory is full, and names unix datagrams.

* It remembers (socket, destination) pairs to count a datagram once. After ``_DATAGRAM_MEMORY``
  pairs it used to stop counting altogether, so a datagram to a new destination reached nobody
  and the coverage could read complete. Past the memory it stops de-duplicating, never counting.
* An AF_UNIX ``sendto`` / ``sendmsg`` with an address needs no ``connect``; it is a path the
  connect wrapper cannot see, so it is reported as the ``unix_socket`` gap like a connect.
"""

from __future__ import annotations

import socket
import sys
from collections.abc import Iterator
from typing import Any

import pytest

from novafabric.replay import _child_observer as obs

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sockets")


class _Events:
    def __init__(self) -> None:
        self.emitted: list[tuple[str, dict[str, Any]]] = []

    def emit(self, name: str, **fields: Any) -> None:
        self.emitted.append((name, fields))


class _Counter:
    def __init__(self) -> None:
        self.events = _Events()
        self.attempts: list[tuple[Any, Any]] = []

    def seen(self, sock: Any, address: Any) -> bool:
        self.attempts.append((sock, address))
        return True


def _observer() -> tuple[obs.SocketPathObserver, _Counter]:
    counter = _Counter()
    observer = obs.SocketPathObserver(counter)  # type: ignore[arg-type]
    observer._active = True  # the audit hook itself is process-global; drive the handler directly
    return observer, counter


@pytest.fixture
def udp() -> Iterator[socket.socket]:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    yield s
    s.close()


@pytest.fixture
def unix_dgram() -> Iterator[socket.socket]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    yield s
    s.close()


def test_a_datagram_is_still_counted_after_the_memory_is_full(udp: socket.socket) -> None:
    observer, counter = _observer()
    extra = 50
    for port in range(20000, 20000 + obs._DATAGRAM_MEMORY + extra):
        observer._hook("socket.sendto", (udp, ("127.0.0.1", port)))
    assert len(counter.attempts) == obs._DATAGRAM_MEMORY + extra


def test_a_repeated_datagram_to_one_destination_is_counted_once_while_memory_lasts(
    udp: socket.socket,
) -> None:
    observer, counter = _observer()
    for _ in range(5):
        observer._hook("socket.sendto", (udp, ("127.0.0.1", 20000)))
    assert len(counter.attempts) == 1


@pytest.mark.parametrize("event", ["socket.sendto", "socket.sendmsg"])
def test_a_unix_datagram_with_an_address_is_a_reported_gap(
    unix_dgram: socket.socket, event: str
) -> None:
    observer, counter = _observer()
    observer._hook(event, (unix_dgram, "/run/proxy.sock"))
    assert counter.events.emitted == [(obs.UNOBSERVED_PATH_EVENT, {"path": "unix_socket"})]
    assert counter.attempts == []


def test_a_unix_send_on_a_connected_socket_is_not_a_new_path(unix_dgram: socket.socket) -> None:
    """``sendmsg`` with no address uses the socket's existing peer: nothing new to name."""
    observer, counter = _observer()
    observer._hook("socket.sendmsg", (unix_dgram, None))
    assert counter.events.emitted == []


def test_a_unix_connect_is_still_reported_once(unix_dgram: socket.socket) -> None:
    observer, counter = _observer()
    observer._hook("socket.connect", (unix_dgram, "/run/proxy.sock"))
    observer._hook("socket.sendto", (unix_dgram, "/run/proxy.sock"))
    assert len(counter.events.emitted) == 1
