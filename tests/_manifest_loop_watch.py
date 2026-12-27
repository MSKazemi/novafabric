"""Where a capsule manifest is parsed: on an event loop or off it, and how many at a time.

For the tests of both servers. A manifest written by :func:`manifest_text` carries a
marker, and every parse of a YAML text that holds it is recorded, so the other YAML a
request reads (configuration, profiles, specs) says nothing.
"""

from __future__ import annotations

import asyncio
import threading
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


def in_request_thread() -> bool:
    """True in a thread the server hands a request's work to, not in a background one."""
    return threading.current_thread().name == "AnyIO worker thread"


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
