"""One failing step of the server's background pass does not stop the other.

The pass refreshes the stats and adds new capsules to the runs index. Both ran
in one ``try``, so a stats error that kept recurring also kept every later
capture out of ``GET /api/runs``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.registry import runs_cache
from novafabric.serve.app import create_app
from novafabric.serve.capsule_watcher import CapsuleWatcher

_TOKEN = "t" * 43
_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {_TOKEN}"}
#: Enough passes that a warning repeated on every one would show.
_PASSES = 3


def _write_capsule(store: Path, run_id: str) -> None:
    capsule = store / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        f"run_id: {run_id}\nstatus: success\ncreated_at: '2026-01-01T00:00:00Z'\n",
        encoding="utf-8",
    )


def _wait_for(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(0.2)


def _refresh_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "refresh failed" in r.getMessage()
    ]


def test_a_recurring_stats_error_does_not_stop_indexing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = tmp_path / "capsules"
    _write_capsule(store, "run-before")
    failures: list[None] = []

    def broken_count(*_: Any) -> int:
        failures.append(None)
        raise RuntimeError("stats boom")

    monkeypatch.setattr(runs_cache, "count_cached_runs", broken_count)
    app = create_app(token=_TOKEN, capsule_dir=store, db_path=tmp_path / "registry.db")
    with TestClient(app) as client:
        _write_capsule(store, "run-after")

        def listed() -> bool:
            runs = client.get("/api/runs", headers=_HEADERS).json()["runs"]
            return "run-after" in {run["run_id"] for run in runs}

        _wait_for(listed, "a stats error kept the new capture out of the list")
        _wait_for(lambda: len(failures) >= _PASSES, "the stats step stopped being tried")

    warnings = _refresh_warnings(caplog)
    assert len(warnings) == 1, warnings
    assert warnings[0].startswith("stats refresh failed") and "stats boom" in warnings[0]


def test_a_recurring_index_error_is_logged_once_and_stats_go_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = tmp_path / "capsules"
    _write_capsule(store, "run-before")
    failures: list[None] = []
    counts: list[None] = []
    count_cached_runs = runs_cache.count_cached_runs

    def broken_poll(self: CapsuleWatcher) -> int:
        failures.append(None)
        raise RuntimeError("index boom")

    def counted(*args: Any) -> int:
        counts.append(None)
        return count_cached_runs(*args)

    monkeypatch.setattr(CapsuleWatcher, "poll_once", broken_poll)
    monkeypatch.setattr(runs_cache, "count_cached_runs", counted)
    app = create_app(token=_TOKEN, capsule_dir=store, db_path=tmp_path / "registry.db")
    with TestClient(app):
        _wait_for(
            lambda: len(failures) >= _PASSES and len(counts) >= _PASSES,
            "a step stopped being tried",
        )

    warnings = _refresh_warnings(caplog)
    assert len(warnings) == 1, warnings
    assert warnings[0].startswith("runs index refresh failed") and "index boom" in warnings[0]
