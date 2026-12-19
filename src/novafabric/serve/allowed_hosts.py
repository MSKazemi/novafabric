"""Which ``Host`` headers ``nova serve`` answers (ADR-0340).

The loopback names are always answered. Every other name is refused -- the
DNS-rebinding guard -- unless the operator lists it, which a reverse proxy that
keeps the public ``Host`` needs. A listed name matches exactly, without the port
and ignoring ASCII case; there are no wildcards. Only ``Host`` is read:
``X-Forwarded-Host`` and ``Forwarded`` say what whoever sent them chose to say.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Iterable, Sequence
from typing import Final
from urllib.parse import urlsplit

from novafabric.serve.auth import is_localhost_host

ALLOWED_HOSTS_ENV: Final[str] = "NOVAFABRIC_SERVE_ALLOWED_HOSTS"

_NAME = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*\.?")
_MAX_NAME_LENGTH: Final[int] = 253
#: A ``Host`` value: a name or a bracketed IPv6 literal, then optionally a port.
_HOST_HEADER = re.compile(r"(?P<name>\[[^\[\]]+\]|[^\[\]:]+)(:[0-9]{1,5})?")


class AllowedHostError(ValueError):
    """A configured allowed host that is not one host name or IP address."""


def _normalise(value: str) -> str:
    """*value* as a browser writes it in ``Host`` (without the port)."""
    refusal = AllowedHostError(
        f"not an allowed host: {value!r}; give one host name or IP address, without "
        "scheme, port, path or wildcard (a non-ASCII name in its xn-- form)"
    )
    name = value.strip()
    if not name.isascii():
        raise refusal
    name = name.lower()
    bare = name[1:-1] if name.startswith("[") and name.endswith("]") else name
    if ":" in bare:
        try:
            address = ipaddress.IPv6Address(bare)
        except ValueError:
            raise refusal from None
        if address.scope_id is not None:
            raise refusal
        return f"[{address.compressed}]"
    if bare != name or len(name) > _MAX_NAME_LENGTH or not _NAME.fullmatch(name):
        raise refusal
    return name


def resolve_allowed_hosts(explicit: Iterable[str] | None = None) -> frozenset[str]:
    """The listed hosts: *explicit* (``--allowed-host``), else the environment.

    Raises:
        AllowedHostError: a value is not one host name or IP address.
    """
    values = list(explicit or ())
    if not values:
        raw = os.environ.get(ALLOWED_HOSTS_ENV, "")
        values = [part for part in raw.split(",") if part.strip()]
    return frozenset(_normalise(value) for value in values)


def is_allowed_host(host_headers: Sequence[str], allowed: frozenset[str]) -> bool:
    """True when a request with these ``Host`` header values is answered.

    Exactly one value is required (RFC 9112 section 3.2), so that no two readers
    of one request can take different hosts from it.
    """
    if len(host_headers) != 1:
        return False
    value = host_headers[0]
    if is_localhost_host(value):
        return True
    match = _HOST_HEADER.fullmatch(value)
    return match is not None and value.isascii() and match["name"].lower() in allowed


def is_own_origin(
    origins: Sequence[str], host: str, allowed: frozenset[str] = frozenset()
) -> bool:
    """True when the ``Origin`` headers allow a WebSocket asked of *host*.

    A browser lets any site open a socket to any server and says who is asking in
    ``Origin``: it must name the same host and port as *host*, or a host the
    operator listed (*allowed*; a proxy that rewrites ``Host`` needs that). A client
    that is not a browser sends none.
    """
    if not origins:
        return True
    if len(origins) != 1:
        return False
    try:
        origin = urlsplit(origins[0])
        asked = urlsplit("//" + host)
        default = {"http": 80, "https": 443}[origin.scheme]
        listed = _HOST_HEADER.fullmatch(origin.netloc)
        if listed is not None and listed["name"].lower() in allowed:
            return True
        return (origin.hostname, origin.port or default) == (
            asked.hostname,
            asked.port or default,
        )
    except (KeyError, ValueError):  # "null", no scheme, a bad port or bracket
        return False
