"""A run-history report that stops at a limit says so."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.registry.runs_cache import ensure_runs_cache, upsert_run  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve import reports  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.report_registry import REPORTS  # noqa: E402

TOKEN = "capped-" + "token-0123456789abcdefABCDEF"
DAY = "2026-07-{:02}T10:00:00+00:00"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    (tmp_path / "runs").mkdir()
    conn = get_connection(tmp_path / "registry.db")
    init_schema(conn)
    conn.close()
    app = create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app, base_url="http://127.0.0.1") as c:
        c.headers.update({"Authorization": f"Bearer {TOKEN}"})
        yield c


def _index(db: Path, count: int) -> None:
    conn = get_connection(db)
    ensure_runs_cache(conn)
    for i in range(count):
        run: dict[str, Any] = {
            "run_id": f"r{i}",
            "created_at": DAY.format(i + 1),
            "status": "success",
            "command": ["old-agent" if i == 0 else "agent"],
        }
        upsert_run(conn, run)
    conn.commit()
    conn.close()


def test_a_run_history_export_says_it_is_cut(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _index(tmp_path / "registry.db", 4)
    spec = REPORTS["run-history"]
    assert spec.max_rows == reports.MAX_REPORT_ROWS
    url = "/api/reports/run-history/export"
    monkeypatch.setitem(REPORTS, "run-history", replace(spec, max_rows=3))
    cut = client.get(url).text
    assert "Only the newest 3 rows" in cut and "r3" in cut and "r0" not in cut
    monkeypatch.setitem(REPORTS, "run-history", replace(spec, max_rows=4))
    whole = client.get(url).text
    assert "Only the newest" not in whole and "r0" in whole


def test_the_builder_asks_for_one_run_more_than_the_export_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[int] = []

    def read(*_args: Any, limit: int, **_kwargs: Any) -> tuple[list[str], list[dict[str, Any]]]:
        asked.append(limit)
        return ["run_id"], [{"run_id": f"r{i}"} for i in range(limit)]

    monkeypatch.setattr(reports, "report_run_history", read)
    _cols, rows, notes, cut = REPORTS["run-history"].rows_and_notes(tmp_path, None, {})
    assert asked == [reports.MAX_REPORT_ROWS + 1]
    assert (len(rows), cut) == (reports.MAX_REPORT_ROWS, True) and "10,000 rows" in notes[0]


def test_the_agent_filter_is_applied_before_the_limit(
    client: TestClient, tmp_path: Path
) -> None:
    _index(tmp_path / "registry.db", 4)
    rows = reports.report_run_history(
        tmp_path / "runs", db_path=tmp_path / "registry.db", agent="old-agent", limit=2
    )[1]
    assert [row["run_id"] for row in rows] == ["r0"]  # older than the newest two


def test_run_history_without_an_index_says_what_the_limit_left_out(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reports, "_cache_conn", lambda db_path: None)  # no usable index
    for i in range(3):
        capsule = tmp_path / "runs" / f"run-{i}"
        capsule.mkdir()
        text = f"run_id: run-{i}\nstatus: success\ncreated_at: '{DAY.format(i + 1)}'\n"
        (capsule / "capsule.yaml").write_text(text, encoding="utf-8")
    url = "/api/reports/run-history"
    body = client.get(url, params={"limit": "2"}).json()
    assert (body["count"], body["total"], body["next_cursor"]) == (2, 3, None)
    assert body["truncated"] is True and "newest 2 rows" in body["notes"][0]
    whole = client.get(url, params={"limit": "3"}).json()
    assert (whole["count"], whole["total"]) == (3, 3)
    assert "truncated" not in whole and "notes" not in whole


def test_a_later_page_of_the_run_history_is_not_a_cut_one(
    client: TestClient, tmp_path: Path
) -> None:
    _index(tmp_path / "registry.db", 3)
    url = "/api/reports/run-history"
    first = client.get(url, params={"limit": "2"}).json()
    last = client.get(url, params={"limit": "2", "cursor": first["next_cursor"]}).json()
    assert (first["total"], last["count"], last["next_cursor"]) == (3, 1, None)
    assert "truncated" not in first and "truncated" not in last
