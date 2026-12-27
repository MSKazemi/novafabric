"""Where a capsule manifest is parsed: on an event loop or off it, and how many at a time.

For the tests of both servers. A manifest written by :func:`manifest_text` carries a
marker, and every parse of a YAML text that holds it is recorded, so the other YAML a
request reads (configuration, profiles, specs) says nothing.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from novafabric import _bounded_yaml

MARKER = "manifest-loop-watch"

#: Over the size above which the servers take large manifests one at a time.
LARGE = 300_000

#: Two ULIDs: some routes accept no other run id.
RUN_ID = "01KE0000000000000000000001"
OTHER_RUN_ID = "01KE0000000000000000000002"


def manifest_text(run_id: str, *, padding: int = 0, extra: str = "") -> str:
    return (
        f"run_id: {run_id}\n"
        "status: success\n"
        "exit_code: 0\n"
        "created_at: '2026-01-01T00:00:00+00:00'\n"
        "command: [python, -V]\n"
        f"{extra}"
        "extensions:\n"
        f"  com.example.note: {MARKER}\n"
        f"  com.example.bulk: '{'x' * padding}'\n"
    )


def holds_marker(stream: object) -> bool:
    if isinstance(stream, str):
        return MARKER in stream
    return isinstance(stream, bytes) and MARKER.encode() in stream


#: The threads that read capsules without a request.
BACKGROUND_THREADS = ("nova-serve-stats-refresh", "nova-capsule-watcher")


def in_request_thread() -> bool:
    """True in a thread a request's work runs in, not in a background one."""
    return threading.current_thread().name not in BACKGROUND_THREADS


def on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def around_parses(monkeypatch: pytest.MonkeyPatch, hook: Callable[[Any], None]) -> None:
    """Call *hook* with the text before each parse of a marked manifest."""
    real = _bounded_yaml._load

    def watched(stream: Any, loader_class: Any) -> Any:
        if holds_marker(stream):
            hook(stream)
        return real(stream, loader_class)

    monkeypatch.setattr(_bounded_yaml, "_load", watched)


def record_parses(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """One entry for each parse of a marked manifest: True when it ran on a loop."""
    parses: list[bool] = []
    around_parses(monkeypatch, lambda _stream: parses.append(on_event_loop()))
    return parses


def _of_a_large_request(stream: Any) -> bool:
    return len(stream) > LARGE and in_request_thread()


def large_parses_at_once(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """In ``[0]``, the most parses of a large marked manifest requests had running."""
    lock = threading.Lock()
    now = [0]
    most = [0]

    def slow(stream: Any) -> None:
        if not _of_a_large_request(stream):
            return
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.2)
        with lock:
            now[0] -= 1

    around_parses(monkeypatch, slow)
    return most


class HeldParse:
    """Holds the first parse of a large marked manifest until :attr:`release` is set."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.texts: list[str] = []
        around_parses(monkeypatch, self._hold)

    def _hold(self, stream: Any) -> None:
        if not _of_a_large_request(stream):
            return
        self.texts.append(stream if isinstance(stream, str) else stream.decode())
        if len(self.texts) == 1:
            self.started.set()
            self.release.wait(40)


def done_within(futures: list[Any], count: int, seconds: float = 15) -> list[Any]:
    """The results of the *futures* done once *count* are, or after *seconds*."""
    deadline = time.monotonic() + seconds
    while sum(f.done() for f in futures) < count and time.monotonic() < deadline:
        time.sleep(0.05)
    return [f.result() for f in futures if f.done()]


def run_get_routes(app: Any) -> list[str]:
    """Every documented GET route that names one run, streams apart."""
    return sorted(
        path
        for path, operations in app.openapi()["paths"].items()
        if "get" in operations
        and ("{run_id}" in path or "{capsule_id}" in path)
        and "stream" not in path
    )


def url_of(path: str, run_id: str) -> str:
    for name in ("{run_id}", "{capsule_id}"):
        path = path.replace(name, run_id)
    return path.replace("{filepath}", "capsule.yaml")
