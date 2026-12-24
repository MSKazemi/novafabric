"""Whether the port a server is about to use is taken, asked before it says it listens."""

from __future__ import annotations

import errno
import os
import socket

#: Exit code of a server that cannot bind its port; uvicorn's own startup-failure code.
EXIT_PORT_IN_USE = 3


def address_in_use(host: str, port: int) -> bool:
    """True when another process holds *host*:*port*.

    Any other problem with the address is left for uvicorn to report.
    """
    try:
        infos = socket.getaddrinfo(
            host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
        )
    except OSError:
        return False
    for family, kind, proto, _name, address in infos:
        try:
            with socket.socket(family, kind, proto) as probe:
                if os.name == "posix":  # as asyncio binds: a port in TIME_WAIT is free
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(address)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return True
    return False
