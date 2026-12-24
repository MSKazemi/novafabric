"""Cross-hook layering coordination (RFC-0001 Option C, sub-track C-3.2).

Some HTTP-stack libraries are layered: ``requests`` calls ``urllib3``
internally, ``boto3`` calls ``urllib3`` internally, and so on. Without
coordination, capturing both layers would record the same outbound
request twice — once by the higher hook (``RequestsHook``) and once by
the lower hook (``Urllib3Hook``).

This module provides a single context-local guard that higher-layer
hooks set while they own the call, and lower-layer hooks check before
recording. Using :class:`contextvars.ContextVar` (not :class:`threading.local`)
so the guard propagates correctly through ``asyncio`` tasks too — a
future async hook layered above ``urllib3`` would Just Work.

Design rule: only the **higher** layer needs to know about the lower.
The lower layer only needs to consult the guard.

Two guards live here. :func:`claim_higher_layer` covers everything the higher
call does (``requests`` over ``urllib3``: the whole send is one request).
:func:`claim_request` covers one request only: an ``httpx`` send whose transport
sends through ``aiohttp`` (``httpx_aiohttp``, behind
``openai.DefaultAioHttpClient``). The httpx send also runs event hooks, auth
flows and redirects, which may make requests of their own, and an ``asyncio``
task started inside it copies the context, so a blanket guard would hide those.
The request claim names the URL being sent and is taken at most once: the first
lower-layer request to that URL is the higher call's own and passes through;
any other request is recorded as usual. Known limit: a redirect that the httpx
client follows itself sends the next hop to another URL, which the claim does
not name, so the lower hook records that hop.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator
from urllib.parse import urlsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}

# True while a higher-layer hook is processing a call that will reach
# the lower layer. Lower-layer hooks must check this before recording.
_in_higher_layer: ContextVar[bool] = ContextVar(
    "novafabric_in_higher_layer_hook", default=False
)


def is_inside_higher_layer() -> bool:
    """Return True if a higher-layer hook is currently processing a call.

    Lower-layer hooks (``urllib3``, future ``boto3`` if added) consult
    this to skip duplicate recording.
    """
    return _in_higher_layer.get()


@contextmanager
def claim_higher_layer() -> Iterator[None]:
    """Mark the current call as owned by a higher-layer hook.

    Higher-layer hooks (``requests``, future layered hooks) wrap the
    underlying transport call inside this context manager so any
    lower-layer hook fired by the same call sees the guard and skips.

    Reset is via :class:`contextvars.Token` so re-entrancy is safe and
    the guard is restored on exception.
    """
    token = _in_higher_layer.set(True)
    try:
        yield
    finally:
        _in_higher_layer.reset(token)


def _request_key(url: str) -> tuple[str, str, int | None, str, str] | None:
    """A URL as the two layers both spell it: scheme and host lower-cased, the
    default port made explicit, an empty path as ``/``. None if it cannot be read."""
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        port = parts.port if parts.port is not None else _DEFAULT_PORTS.get(scheme)
        return (scheme, (parts.hostname or "").lower(), port, parts.path or "/", parts.query)
    except ValueError:
        return None


@dataclass
class _ClaimedRequest:
    key: tuple[str, str, int | None, str, str]
    taken: bool = False


_claimed_request: ContextVar[_ClaimedRequest | None] = ContextVar(
    "novafabric_claimed_request", default=None
)


@contextmanager
def claim_request(url: str) -> Iterator[None]:
    """Mark *url* as the one request a higher-layer hook is recording.

    The first lower-layer request to the same URL inside this context is the
    higher call's own: :func:`take_claimed_request` returns True for it, once.
    A URL that cannot be read claims nothing.
    """
    key = _request_key(url)
    token = _claimed_request.set(_ClaimedRequest(key) if key is not None else None)
    try:
        yield
    finally:
        with suppress(ValueError):  # closed from another context
            _claimed_request.reset(token)


def take_claimed_request(url: str) -> bool:
    """True, once, when *url* is the request a higher-layer hook claimed here.

    Lower-layer hooks call this before recording and pass the call through on
    True. Any other request, a second request to the same URL, and one made by a
    task that outlived the higher call after the claim was taken, return False
    and are recorded as usual.
    """
    claimed = _claimed_request.get()
    if claimed is None or claimed.taken or _request_key(url) != claimed.key:
        return False
    claimed.taken = True
    return True
