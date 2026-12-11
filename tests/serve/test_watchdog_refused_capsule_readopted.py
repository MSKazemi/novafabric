"""A directory the full pending set refused is looked at again once there is room.

When the pending set was full, a new capture's directory was refused a slot and
the overflow flag made polls rescan. The rescan finds only manifests that
exist, so a capture still running was not indexed by it; and once the pending
set drained below its bound (a stale directory deleted, another capture
finished) the flag was no longer set, and nothing ever looked at the refused
directory again: its run never reached the index. Events are injected into the
queue directly, so these tests do not depend on inotify timing.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import yaml

pytest.importorskip("watchdog")

from novafabric.registry.runs_cache import count_cached_runs, ensure_runs_cache  # noqa: E402
from novafabric.serve.capsule_watcher import WatchdogBackend  # noqa: E402


def _write_manifest(d: Path) -> None:
    (d / "capsule.yaml").write_text(
        yaml.dump(
            {
                "run_id": d.name,
                "status": "success",
                "created_at": "2026-12-11T10:00:00Z",
                "finished_at": "2026-12-11T10:00:01Z",
                "exit_code": 0,
                "command": ["python", "agent.py"],
            }
        )
    )


@pytest.fixture
def env(tmp_path: Path):
    caps = tmp_path / "caps"
    caps.mkdir()
    conn = sqlite3.connect(str(tmp_path / "r.db"))
    conn.row_factory = sqlite3.Row
    ensure_runs_cache(conn)
    backend = WatchdogBackend(caps)
    yield caps, conn, backend
    backend.close()
    conn.close()


def _queue_new_dir(backend: WatchdogBackend, caps: Path, name: str) -> Path:
    d = caps / name
    d.mkdir()
    backend._queue.put_nowait(d)
    return d


def test_a_refused_running_capture_is_readopted_when_a_stale_dir_goes(env) -> None:
    caps, conn, backend = env
    backend.PENDING_MAX = 2
    stale_0 = _queue_new_dir(backend, caps, "stale_0")
    stale_1 = _queue_new_dir(backend, caps, "stale_1")
    running = _queue_new_dir(backend, caps, "running")

    backend.poll_once(caps, conn)
    assert backend._pending == {stale_0, stale_1}
    assert running not in backend._pending  # refused: the set was full

    # A stale directory is removed (retention, an operator): room again, while
    # the refused capture is still running.
    stale_0.rmdir()
    backend.poll_once(caps, conn)
    assert running in backend._pending, "the refused capture must be re-adopted"
    assert stale_0 not in backend._pending

    _write_manifest(running)
    backend.poll_once(caps, conn)
    conn.commit()
    assert count_cached_runs(conn) == 1
    assert running not in backend._pending


def test_the_refusal_is_remembered_while_the_set_stays_full(env) -> None:
    caps, conn, backend = env
    backend.PENDING_MAX = 1
    first = _queue_new_dir(backend, caps, "first")
    second = _queue_new_dir(backend, caps, "second")

    backend.poll_once(caps, conn)
    assert backend._pending == {first}
    backend.poll_once(caps, conn)  # still full: no room to re-adopt yet
    assert backend._pending == {first}
    assert backend._refused
    assert backend._overflowed.is_set()

    _write_manifest(first)
    backend.poll_once(caps, conn)  # first indexed, then second re-adopted
    conn.commit()
    assert count_cached_runs(conn) == 1
    assert backend._pending == {second}

    _write_manifest(second)
    backend.poll_once(caps, conn)
    conn.commit()
    assert count_cached_runs(conn) == 2
    assert backend._pending == set()
    assert not backend._refused
    assert not backend._overflowed.is_set()


def test_no_sweep_without_a_refusal(env, monkeypatch: pytest.MonkeyPatch) -> None:
    caps, conn, backend = env
    calls: list[int] = []
    monkeypatch.setattr(backend, "_adopt_unfinished", lambda: calls.append(1))
    run = _queue_new_dir(backend, caps, "run")
    backend.poll_once(caps, conn)
    assert run in backend._pending
    assert calls == []  # the sweep runs only after a refusal
