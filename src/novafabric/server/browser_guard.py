"""Keep web pages away from a ``nova server`` that asks for no credential.

With ``insecure_no_auth`` every request is anonymous admin, so a page open in the
user's browser could use the API: across sites with a "simple" request (a multipart
upload needs no preflight), or, after rebinding its own name to this machine, with
any request and its answer. With authentication on, a page has no token to send and
this guard is not installed.

``Origin``, when sent, must name the host asked. ``Host`` is checked on every
connection: it must be a loopback name, an IP address, the bind host, or a name
listed in :data:`ALLOWED_HOSTS_ENV`.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Final

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from novafabric.serve.allowed_hosts import is_allowed_host, is_own_origin, resolve_allowed_hosts
from novafabric.server.errors import error_response

#: Names a reverse proxy or sidecar on this machine keeps in ``Host``, comma-separated.
ALLOWED_HOSTS_ENV: Final[str] = "NOVAFABRIC_SERVER_ALLOWED_HOSTS"

#: An identity provider posts here from its own origin; the route changes nothing.
_CROSS_ORIGIN_PATH: Final[str] = "/auth/saml/acs"


def listed_hosts() -> frozenset[str]:
    """The names in :data:`ALLOWED_HOSTS_ENV`.

    Raises:
        AllowedHostError: :data:`ALLOWED_HOSTS_ENV` holds a value that is not a host.
    """
    values = [v for v in os.environ.get(ALLOWED_HOSTS_ENV, "").split(",") if v.strip()]
    # Guarded: resolve_allowed_hosts falls back to nova serve's variable when empty.
    return resolve_allowed_hosts(values) if values else frozenset()


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _is_port(suffix: str) -> bool:
    """True for what may follow a host: nothing, or ``:<digits>``."""
    return not suffix or (suffix.startswith(":") and suffix[1:].isdigit())


def _host_allowed(hosts: list[str], allowed: frozenset[str]) -> bool:
    if is_allowed_host(hosts, allowed):
        return True
    if len(hosts) != 1:
        return False
    # An IPv6 literal is bracketed; anything else ends at the port.
    if hosts[0].startswith("["):
        address, closed, port = hosts[0][1:].partition("]")
        return bool(closed) and ":" in address and _is_ip(address) and _is_port(port)
    return _is_ip(hosts[0].partition(":")[0])


class BrowserGuardMiddleware:
    """403 for a request a web page could have sent. See the module docstring."""

    def __init__(self, app: ASGIApp, *, bind_host: str, listed: frozenset[str]) -> None:
        self.app = app
        # A listed name is also trusted as an Origin, on any port; the bind host is not.
        self.listed = listed
        self.hosts = listed | {bind_host.lower()}

    def _refusal(self, scope: Scope) -> str | None:
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        if not _host_allowed(hosts, self.hosts):
            return f"Host not allowed (see {ALLOWED_HOSTS_ENV})"
        if scope["path"].rstrip("/").endswith(_CROSS_ORIGIN_PATH):
            return None
        if not is_own_origin(headers.getlist("origin"), headers.get("host", ""), self.listed):
            return "cross-origin request refused"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (reason := self._refusal(scope)) is not None:
            await error_response(403, "forbidden_origin", reason)(scope, receive, send)
            return
        await self.app(scope, receive, send)
