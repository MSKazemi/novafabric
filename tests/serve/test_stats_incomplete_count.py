"""``GET /api/stats`` counts captures that stopped part way (#273).

A capsule left by a killed or disk-full ``nova capture`` keeps
``metadata.capture_incomplete`` in its ``capsule.yaml``; the run list flags it
with ``capture_incomplete: true``. ``/api/stats`` reports how many such runs the
store holds in the additive ``incomplete_run_count`` field, on both the
runs-index path and the filesystem fallback, so the Home tiles can be exact.
The count is bounded per refresh: a store larger than one pass reads is
reported as ``None`` (not counted yet), never as a partial number.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture.capsule import CapsuleWriter  # noqa: E402
from novafabric.capture.finalize import write_redacted_manifest  # noqa: E402
from novafabric.capture.secrets import SecretScannerV0  # noqa: E402
from novafabric.registry.runs_cache import build_runs_index, ensure_runs_cache  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.capsule_loader import (  # noqa: E402
    IncompleteRunCounter,
    discover_capsule_dirs,
)

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321"}
INCOMPLETE = "01INCOMPLETE0000000000000A"
FINISHED = "01FINISHED00000000000000AA"


def _capsule(base: Path, run_id: str, *, finished: bool) -> Path:
    """A capsule written by the real writer; *finished* writes the final manifest."""
    writer = CapsuleWriter(run_id=run_id, base_dir=base)
    writer.open()
    manifest = {
        "run_id": run_id,
        "status": "success",
        "exit_code": 0,
        "created_at": f"2026-12-02T10:00:0{int(finished)}+00:00",
        "command": ["python", "agent.py"],
    }
    returned, _ = write_redacted_manifest(
        manifest,
        scanner=SecretScannerV0(capsule_dir=writer.capsule_dir, run_id=run_id),
        proof={},
        writer=writer,
        run_id=run_id,
    )
    if finished:  # what finalize_capsule's last write does: the unmarked manifest
        import yaml

        writer.write_text("capsule.yaml", yaml.dump(returned, allow_unicode=True))
    return writer.capsule_dir


def _stats(base: Path, db_path: Path, *, indexed: bool) -> dict:  # type: ignore[type-arg]
    if indexed:  # a populated runs index: /api/stats takes its fast path
        conn = get_connection(db_path)
        try:
            init_schema(conn)
            ensure_runs_cache(conn)
            build_runs_index(base, conn)
            conn.commit()
        finally:
            conn.close()
    app = create_app(token=TOKEN, capsule_dir=base, db_path=db_path, static_dir=None)
    with TestClient(app) as client:
        response = client.get("/api/stats", headers={**HEADERS, "Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


@pytest.mark.parametrize("indexed", [True, False], ids=["runs-index", "filesystem"])
def test_stats_counts_the_incomplete_capture(tmp_path: Path, indexed: bool) -> None:
    base = tmp_path / "runs"
    _capsule(base, INCOMPLETE, finished=False)
    _capsule(base, FINISHED, finished=True)
    body = _stats(base, tmp_path / "registry.db", indexed=indexed)
    assert body["incomplete_run_count"] == 1
    # It is also counted by its recorded status, as before.
    assert body["run_count"] == 2
    assert body["passed_run_count"] == 2


@pytest.mark.parametrize("indexed", [True, False], ids=["runs-index", "filesystem"])
def test_stats_counts_zero_when_every_capture_finished(tmp_path: Path, indexed: bool) -> None:
    base = tmp_path / "runs"
    _capsule(base, FINISHED, finished=True)
    body = _stats(base, tmp_path / "registry.db", indexed=indexed)
    assert body["incomplete_run_count"] == 0
    assert body["run_count"] == 1


def test_stats_counts_zero_with_no_capsules(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    base.mkdir()
    body = _stats(base, tmp_path / "registry.db", indexed=False)
    assert body["incomplete_run_count"] == 0
    assert body["run_count"] == 0


def test_counter_reports_none_until_every_capsule_was_checked(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    _capsule(base, INCOMPLETE, finished=False)
    _capsule(base, FINISHED, finished=True)
    dirs = discover_capsule_dirs(base)
    counter = IncompleteRunCounter(max_reads=1)
    assert counter.count(dirs) is None  # one of two read: not a partial number
    assert counter.count(dirs) == 1  # the second pass reads the other one


def test_counter_rereads_a_manifest_that_changed(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    capsule = _capsule(base, INCOMPLETE, finished=False)
    counter = IncompleteRunCounter()
    assert counter.count(discover_capsule_dirs(base)) == 1
    # Finalization replaces capsule.yaml with the unmarked manifest.
    (capsule / "capsule.yaml").unlink()
    (capsule / "capsule.yaml").write_text(f"run_id: {INCOMPLETE}\nstatus: success\n")
    assert counter.count(discover_capsule_dirs(base)) == 0


def test_counter_forgets_capsules_no_longer_listed_and_never_raises(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    capsule = _capsule(base, INCOMPLETE, finished=False)
    counter = IncompleteRunCounter()
    assert counter.count([capsule]) == 1
    assert counter.count([]) == 0
    assert counter.count([tmp_path / "missing"]) == 0


def test_counter_stops_at_its_byte_budget_and_continues_next_pass(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    _capsule(base, INCOMPLETE, finished=False)
    _capsule(base, FINISHED, finished=True)
    dirs = discover_capsule_dirs(base)
    largest = max((d / "capsule.yaml").stat().st_size for d in dirs)
    # Room for one manifest per pass, not two: never a partial number.
    counter = IncompleteRunCounter(max_bytes=largest + 1)
    assert counter.count(dirs) is None
    assert counter.count(dirs) == 1


def test_counter_reads_one_manifest_even_over_a_tiny_budget(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    _capsule(base, INCOMPLETE, finished=False)
    counter = IncompleteRunCounter(max_bytes=1)  # still makes progress
    assert counter.count(discover_capsule_dirs(base)) == 1


def test_counter_skips_a_linked_manifest(tmp_path: Path) -> None:
    real = _capsule(tmp_path / "elsewhere", INCOMPLETE, finished=False)
    linked = tmp_path / "runs" / "linked"
    linked.mkdir(parents=True)
    (linked / "capsule.yaml").symlink_to(real / "capsule.yaml")
    assert IncompleteRunCounter().count([linked]) == 0


def test_stats_does_not_count_a_linked_capsule_dir_or_manifest(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    _capsule(base, FINISHED, finished=True)
    real = _capsule(tmp_path / "elsewhere", INCOMPLETE, finished=False)
    (base / "linked-dir").symlink_to(real, target_is_directory=True)
    (base / "linked-manifest").mkdir()
    (base / "linked-manifest" / "capsule.yaml").symlink_to(real / "capsule.yaml")
    body = _stats(base, tmp_path / "registry.db", indexed=True)
    assert body["incomplete_run_count"] == 0
    assert body["run_count"] == 1


def test_stats_refuses_the_incomplete_count_when_the_index_is_behind(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    _capsule(base, FINISHED, finished=True)
    db_path = tmp_path / "registry.db"
    conn = get_connection(db_path)
    try:  # index only the finished run, then a capture the index has not seen
        init_schema(conn)
        ensure_runs_cache(conn)
        build_runs_index(base, conn)
        conn.commit()
    finally:
        conn.close()
    _capsule(base, INCOMPLETE, finished=False)
    app = create_app(token=TOKEN, capsule_dir=base, db_path=db_path, static_dir=None)
    # No lifespan: the background refresh would index the new capsule first.
    body = TestClient(app).get("/api/stats", headers={**HEADERS, "Authorization": f"Bearer {TOKEN}"}).json()
    assert body["aggregate"]["computable"] is False
    assert body["run_count"] is None
    assert body["incomplete_run_count"] is None  # refused with the run counts, not 1
