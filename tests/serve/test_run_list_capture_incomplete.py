"""``nova serve`` marks a run whose capture stopped part way (epic #273).

A capsule left by a killed or disk-full ``nova capture`` keeps the status its
first manifest recorded (often ``success``) and ``metadata.capture_incomplete``.
The run list and the run detail add ``capture_incomplete: true`` for it, on both
the runs-cache path and the filesystem fallback, so it is never shown as a
finished success. A finished run carries no such field (the field is additive
and optional; the status enum is unchanged).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture.capsule import CapsuleWriter  # noqa: E402
from novafabric.capture.finalize import write_redacted_manifest  # noqa: E402
from novafabric.capture.secrets import SecretScannerV0  # noqa: E402
from novafabric.registry.runs_cache import (  # noqa: E402
    build_runs_index,
    ensure_runs_cache,
    query_runs,
)
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.capsule_loader import (  # noqa: E402
    list_run_summaries,
    load_full_capsule,
    mark_capture_incomplete,
)

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**HEADERS, "Authorization": f"Bearer {TOKEN}"}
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


@pytest.fixture
def runs(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    _capsule(base, INCOMPLETE, finished=False)
    _capsule(base, FINISHED, finished=True)
    return base


def _by_id(rows: list[dict]) -> dict[str, dict]:  # type: ignore[type-arg]
    return {row["run_id"]: row for row in rows}


def test_filesystem_summaries_flag_only_the_incomplete_run(runs: Path) -> None:
    rows = _by_id(list_run_summaries(runs))
    assert rows[INCOMPLETE]["capture_incomplete"] is True
    assert rows[INCOMPLETE]["status"] == "success"  # the enum is not changed
    assert "capture_incomplete" not in rows[FINISHED]


def test_cached_rows_are_flagged_from_the_capsule(runs: Path, tmp_path: Path) -> None:
    conn = get_connection(tmp_path / "registry.db")
    try:
        init_schema(conn)
        ensure_runs_cache(conn)
        build_runs_index(runs, conn)
        page, _total = query_runs(conn)
    finally:
        conn.close()
    rows = _by_id(mark_capture_incomplete(page))
    assert rows[INCOMPLETE]["capture_incomplete"] is True
    assert "capture_incomplete" not in rows[FINISHED]


def test_marking_never_raises_on_a_missing_or_absent_path() -> None:
    rows = [{"run_id": "a"}, {"run_id": "b", "capsule_path": "/nonexistent/x"}]
    assert mark_capture_incomplete(rows) == [
        {"run_id": "a"},
        {"run_id": "b", "capsule_path": "/nonexistent/x"},
    ]


def test_run_detail_flags_only_the_incomplete_run(runs: Path) -> None:
    assert load_full_capsule(runs / INCOMPLETE)["capture_incomplete"] is True
    assert "capture_incomplete" not in load_full_capsule(runs / FINISHED)


@pytest.fixture
def client(runs: Path, tmp_path: Path) -> Iterator[TestClient]:
    db_path = tmp_path / "registry.db"
    conn = get_connection(db_path)
    try:  # a populated runs cache: /api/runs reads it, not the filesystem
        init_schema(conn)
        ensure_runs_cache(conn)
        build_runs_index(runs, conn)
        conn.commit()
    finally:
        conn.close()
    app = create_app(token=TOKEN, capsule_dir=runs, db_path=db_path, static_dir=None)
    with TestClient(app) as c:
        yield c


def test_api_run_list_and_detail_carry_the_field(client: TestClient) -> None:
    listed = client.get("/api/runs", headers=AUTH_HEADERS)
    assert listed.status_code == 200, listed.text
    rows = _by_id(listed.json()["runs"])
    assert rows[INCOMPLETE]["capture_incomplete"] is True
    assert "capture_incomplete" not in rows[FINISHED]

    detail = client.get(f"/api/runs/{INCOMPLETE}", headers=AUTH_HEADERS)
    assert detail.status_code == 200, detail.text
    assert detail.json()["capture_incomplete"] is True
    finished = client.get(f"/api/runs/{FINISHED}", headers=AUTH_HEADERS)
    assert "capture_incomplete" not in finished.json()


def test_api_run_search_carries_the_field(client: TestClient) -> None:
    searched = client.get("/api/runs/search", headers=AUTH_HEADERS)
    assert searched.status_code == 200, searched.text
    rows = _by_id(searched.json()["items"])
    assert rows[INCOMPLETE]["capture_incomplete"] is True
    assert "capture_incomplete" not in rows[FINISHED]
