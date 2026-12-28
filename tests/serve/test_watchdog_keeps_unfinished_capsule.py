"""The watchdog backend keeps a capsule directory until its capsule.yaml arrives.

A capture creates ``<capsule_dir>/<run_id>/`` when it starts and writes
``capsule.yaml`` at finalize. The directory's create event was drained by the
next poll, found no manifest, and was dropped, so a run captured while
``nova serve`` was watching never reached the runs index. Same for a capture
already running when the watch started. Events are injected into the queue
directly, so these tests do not depend on inotify timing.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import yaml

pytest.importorskip("watchdog")

from novafabric.registry.runs_cache import count_cached_runs, ensure_runs_cache  # noqa: E402
from novafabric.serve.capsule_watcher import WatchdogBackend  # noqa: E402


def _write_manifest(d: Path, run_id: str) -> None:
    (d / "capsule.yaml").write_text(
        yaml.dump(
            {
                "run_id": run_id,
                "status": "success",
                "created_at": "2026-12-11T10:00:00Z",
                "finished_at": "2026-12-11T10:00:01Z",
                "exit_code": 0,
                "command": ["python", "agent.py"],
            }
        )
    )


@pytest.fixture
def setup(tmp_path: Path):
    caps = tmp_path / "caps"
    caps.mkdir()
    conn = sqlite3.connect(str(tmp_path / "r.db"))
    conn.row_factory = sqlite3.Row
    ensure_runs_cache(conn)
    backends: list[WatchdogBackend] = []

    def make() -> WatchdogBackend:
        backend = WatchdogBackend(caps)
        backends.append(backend)
        return backend

    yield caps, conn, make
    for backend in backends:
        backend.close()
    conn.close()


def test_a_run_whose_manifest_comes_after_the_event_is_indexed(setup) -> None:
    caps, conn, make = setup
    backend = make()
    run = caps / "run_in_progress"
    run.mkdir()
    backend._queue.put_nowait(run)

    assert backend.poll_once(caps, conn) == 0
    assert count_cached_runs(conn) == 0
    assert run in backend._pending

    _write_manifest(run, "run_in_progress")
    assert backend.poll_once(caps, conn) == 1
    conn.commit()
    assert count_cached_runs(conn) == 1
    assert run not in backend._pending


def test_a_capture_running_when_the_watch_starts_is_indexed(setup) -> None:
    caps, conn, make = setup
    run = caps / "already_running"
    run.mkdir()  # created before the watch: no create event will come
    backend = make()

    assert run in backend._pending
    _write_manifest(run, "already_running")
    assert backend.poll_once(caps, conn) == 1
    conn.commit()
    assert count_cached_runs(conn) == 1


def test_a_finished_capsule_present_at_start_is_not_pending(setup) -> None:
    caps, _conn, make = setup
    done = caps / "done"
    done.mkdir()
    _write_manifest(done, "done")
    backend = make()
    assert done not in backend._pending


def test_a_directory_that_disappears_is_forgotten(setup) -> None:
    caps, conn, make = setup
    backend = make()
    run = caps / "gone"
    run.mkdir()
    backend._queue.put_nowait(run)
    backend.poll_once(caps, conn)
    assert run in backend._pending

    run.rmdir()
    backend.poll_once(caps, conn)
    assert run not in backend._pending


def test_a_link_is_never_kept_or_indexed(setup, tmp_path: Path) -> None:
    caps, conn, make = setup
    outside = tmp_path / "outside"
    outside.mkdir()
    link = caps / "linked"
    link.symlink_to(outside, target_is_directory=True)
    backend = make()
    assert link not in backend._pending

    backend._queue.put_nowait(link)
    _write_manifest(outside, "linked")
    assert backend.poll_once(caps, conn) == 0
    assert link not in backend._pending
    assert count_cached_runs(conn) == 0


def test_a_linked_manifest_is_dropped_not_kept(setup, tmp_path: Path) -> None:
    caps, conn, make = setup
    backend = make()
    run = caps / "linked_manifest"
    run.mkdir()
    target = tmp_path / "elsewhere.yaml"
    _write_manifest(tmp_path, "x")
    (tmp_path / "capsule.yaml").rename(target)
    (run / "capsule.yaml").symlink_to(target)
    backend._queue.put_nowait(run)

    assert backend.poll_once(caps, conn) == 0
    assert run not in backend._pending


def test_pending_is_bounded_and_overflow_degrades_to_a_rescan(setup) -> None:
    caps, conn, make = setup
    backend = make()
    backend.PENDING_MAX = 2
    runs = []
    for i in range(3):
        run = caps / f"busy_{i}"
        run.mkdir()
        runs.append(run)
        backend._queue.put_nowait(run)

    backend.poll_once(caps, conn)
    assert backend._pending == {runs[0], runs[1]}
    assert backend._overflowed.is_set()

    # Still saturated and nothing finished: the rescan keeps being requested.
    backend.poll_once(caps, conn)
    assert backend._overflowed.is_set()
    assert count_cached_runs(conn) == 0

    # The one refused a slot finishes first: the rescan, not the set, finds it.
    _write_manifest(runs[2], runs[2].name)
    backend.poll_once(caps, conn)
    conn.commit()
    assert count_cached_runs(conn) == 1

    for run in runs[:2]:
        _write_manifest(run, run.name)
    backend.poll_once(caps, conn)
    conn.commit()
    assert count_cached_runs(conn) == 3
    assert backend._pending == set()
    assert not backend._overflowed.is_set()


def test_a_run_the_registry_would_not_take_stays_queued(setup, tmp_path: Path) -> None:
    caps, conn, make = setup
    backend = make()
    runs = [caps / "run_a", caps / "run_b"]
    for run in runs:
        run.mkdir()
        _write_manifest(run, run.name)
        backend._queue.put_nowait(run)
    conn.execute("PRAGMA busy_timeout=20")
    other = sqlite3.connect(str(tmp_path / "r.db"))
    other.execute("BEGIN IMMEDIATE")

    assert backend.poll_once(caps, conn) == 0
    assert set(runs) <= backend._pending

    other.rollback()
    other.close()
    assert backend.poll_once(caps, conn) == 2
    # Committed: another connection sees the rows.
    with sqlite3.connect(str(tmp_path / "r.db")) as reader:
        assert count_cached_runs(reader) == 2
    assert not backend._pending
