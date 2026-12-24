"""Network events for the redirect hops of one recorded call.

HTTP capture writes one record, and one network event, for the URL the program asked
for. A redirect to another scheme, host or port reaches a server
the capsule would otherwise not name, so each such hop gets a network event of its own.
A hop on the asked origin adds none, and a retry is part of the hop it repeats.
A hop's URL is recorded without its query and fragment (:func:`url_without_query`).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from novafabric.capture.event_recorder import _is_ai_api, get_current_recorder
from novafabric.capture.events import url_without_query
from novafabric.capture.hooks._fail_open import fail_open

_NETWORK_EVENTS_STREAM = "network_events.jsonl"
_DEFAULT_PORTS = {"http": 80, "https": 443}


@dataclass
class Hop:
    method: str
    url: str
    started: float
    status_code: int | None = None
    response_size_bytes: int | None = None
    duration_ms: float = 0.0


@dataclass
class HopTrail:
    """The redirect hops of one recorded call, in the order they were sent."""

    asked_url: str
    hops: list[Hop] = field(default_factory=list)
    _open: Hop | None = None

    def open(self, method: str, url: str) -> None:
        current = self._open
        if current is not None and (current.method, current.url) == (method, url):
            return  # sent again before it answered: a retry
        self._open = Hop(method, url, time.monotonic())
        self.hops.append(self._open)

    def close(self, status_code: int | None, response_size_bytes: int | None = None) -> None:
        """The hop being sent answered (or failed). Nothing to do without one."""
        hop, self._open = self._open, None
        if hop is not None:
            hop.status_code = status_code
            hop.response_size_bytes = response_size_bytes
            hop.duration_ms = float(int((time.monotonic() - hop.started) * 1000))


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port if parts.port is not None else _DEFAULT_PORTS.get(scheme)
    return scheme, (parts.hostname or "").rstrip("."), port


def record_hop_events(library: str, trail: HopTrail) -> None:
    """One network event per hop of *trail* that left the asked origin. Never raises."""
    for hop in trail.hops:
        with fail_open(library, _NETWORK_EVENTS_STREAM):
            recorder = get_current_recorder()
            if recorder is None or _origin(hop.url) == _origin(trail.asked_url):
                continue
            parts = urlsplit(hop.url)
            recorder.record_network_event(
                method=hop.method,
                url=url_without_query(hop.url),
                host=parts.hostname or "",
                port=parts.port,
                status_code=hop.status_code or None,
                response_size_bytes=hop.response_size_bytes,
                duration_ms=hop.duration_ms,
                library=library,
                is_ai_api=_is_ai_api(hop.url),
            )
