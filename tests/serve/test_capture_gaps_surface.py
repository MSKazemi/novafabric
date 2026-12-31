"""``nova serve`` says when a run's call counts are not the whole run.

A runner or adapter that could not record calls leaves ``metadata.wire_capture``
(or ``tags.wire_capture``) in the manifest, and the counts are then 0. The run
list, the run detail and the reports add ``capture_gaps`` for such a run, on the
runs-cache path and the filesystem fallback, so a 0 is not read as "no call was
made". A run with nothing missing carries no such field.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric._capture_gaps import call_gap_text, capsule_capture_gaps  # noqa: E402
from novafabric.registry.runs_cache import build_runs_index, ensure_runs_cache  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve import reports  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
GAP = "01GAPGAPGAPGAPGAPGAPGAPGAP"
WHOLE = "01WHOLEWHOLEWHOLEWHOLEWHOL"
ADAPTER = "01ADAPTERADAPTERADAPTERADA"


def _capsule(base: Path, run_id: str, second: int, **extra: Any) -> None:
    directory = base / run_id
    directory.mkdir(parents=True)
    manifest = {
        "run_id": run_id,
        "status": "success",
        "exit_code": 0,
        "created_at": f"2026-12-02T10:00:0{second}+00:00",
        "command": ["python", "agent.py"],
        "model_call_count": 0,
        "tool_call_count": 0,
        **extra,
    }
    (directory / "capsule.yaml").write_text(yaml.dump(manifest), encoding="utf-8")


@pytest.fixture
def runs(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    _capsule(base, GAP, 3, metadata={"wire_capture": "unavailable", "wire_capture_reason": "r"})
    _capsule(base, ADAPTER, 2, tags={"wire_capture": "none-active"})
    _capsule(base, WHOLE, 1, metadata={"wire_capture": "installed", "wire_capture_hooks": "httpx"})
    return base


def _client(runs: Path, db_path: Path) -> TestClient:
    return TestClient(create_app(token=TOKEN, capsule_dir=runs, db_path=db_path))


@pytest.fixture(params=["index", "no-index"])
def client(request: pytest.FixtureRequest, runs: Path, tmp_path: Path) -> TestClient:
    db_path = tmp_path / "registry.db"
    if request.param == "index":
        conn = get_connection(db_path)
        try:
            init_schema(conn)
            ensure_runs_cache(conn)
            build_runs_index(runs, conn)
        finally:
            conn.close()
    return _client(runs, db_path)


def _gaps(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {row["run_id"]: row.get("capture_gaps") for row in rows}


EXPECTED = {
    GAP: {"wire_capture": "unavailable"},
    ADAPTER: {"wire_capture": "none-active"},
    WHOLE: None,
}


@pytest.mark.parametrize("path,key", [("/api/runs", "runs"), ("/api/runs/search", "items")])
def test_run_lists_name_the_gap(client: TestClient, path: str, key: str) -> None:
    body = client.get(path, headers=HEADERS).json()
    assert _gaps(body[key]) == EXPECTED
    assert "wire_capture_reason" not in str(body)


def test_run_detail_names_the_gap(client: TestClient) -> None:
    assert client.get(f"/api/runs/{GAP}", headers=HEADERS).json()["capture_gaps"] == EXPECTED[GAP]
    assert "capture_gaps" not in client.get(f"/api/runs/{WHOLE}", headers=HEADERS).json()


def test_run_history_report_has_a_column_only_where_a_run_has_a_gap(client: TestClient) -> None:
    body = client.get("/api/reports/run-history", headers=HEADERS).json()
    assert "capture_gaps" in body["columns"]
    assert _gaps(body["rows"]) == {
        GAP: "wire_capture=unavailable",
        ADAPTER: "wire_capture=none-active",
        WHOLE: None,
    }
    csv = client.get("/api/reports/run-history?format=csv", headers=HEADERS).text
    assert "capture_gaps" in csv.splitlines()[0]
    assert "wire_capture=unavailable" in csv


@pytest.mark.parametrize("name", ["executive-summary", "cost-burn"])
def test_summed_reports_say_how_many_runs_may_lack_calls(client: TestClient, name: str) -> None:
    body = client.get(f"/api/reports/{name}", headers=HEADERS).json()
    assert "runs_with_capture_gaps" in body["columns"]
    assert [row["runs_with_capture_gaps"] for row in body["rows"]] == [2]


def test_reports_without_a_gap_are_unchanged(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    _capsule(base, WHOLE, 1, metadata={"wire_capture": "installed"})
    columns, _rows = reports.report_run_history(base)
    assert columns == reports.RUN_HISTORY_COLS
    for report in (reports.report_executive_summary, reports.report_cost_burn):
        columns, _rows = report(base)
        assert "runs_with_capture_gaps" not in columns


@pytest.mark.parametrize(
    "extra,expected",
    [
        ({"metadata": {"in_pod_capsule_sync": "failed"}}, {"in_pod_capsule_sync": "failed"}),
        ({"metadata": {"wire_capture": "something new"}}, {"wire_capture": "unrecognised"}),
        ({"metadata": {"wire_capture": "installed"}}, None),
        ({"command": ["echo", "wire_capture: unavailable"]}, None),
    ],
)
def test_only_recorded_fixed_words_are_reported(
    tmp_path: Path, extra: dict[str, Any], expected: dict[str, str] | None
) -> None:
    _capsule(tmp_path, GAP, 1, **extra)
    rows = [{"run_id": GAP, "capsule_path": str(tmp_path / GAP)}, {"run_id": "no-path"}]
    from novafabric._capture_gaps import mark_capture_gaps

    assert _gaps(mark_capture_gaps(rows)) == {GAP: expected, "no-path": None}


@pytest.mark.parametrize(
    "text",
    [
        '{"run_id": "r", "metadata": {"wire_capture":"unavailable"}}',
        "run_id: r\nmetadata:\n  'wire_capture': 'unavailable'\n",
        'run_id: r\nmetadata:\n  "wire_capture" : unavailable\n',
        # Larger than 4 MiB and within the 16 MiB a manifest may have.
        "run_id: r\nnote: " + "x" * (5 * 1024 * 1024) + "\nmetadata:\n  wire_capture: unavailable\n",
    ],
    ids=["json", "single-quoted", "double-quoted", "five-mib"],
)
def test_the_gap_is_found_however_the_manifest_is_written(tmp_path: Path, text: str) -> None:
    (tmp_path / "capsule.yaml").write_text(text, encoding="utf-8")

    assert capsule_capture_gaps(tmp_path) == {"wire_capture": "unavailable"}


@pytest.mark.parametrize(
    "text",
    [None, "metadata: {wire_capture: unavailable", "x" * (16 * 1024 * 1024 + 1)],
    ids=["missing", "malformed", "too-large"],
)
def test_a_manifest_that_cannot_be_read_is_not_answered_as_without_gaps(
    tmp_path: Path, text: str | None
) -> None:
    if text is not None:
        (tmp_path / "capsule.yaml").write_text(text, encoding="utf-8")

    assert capsule_capture_gaps(tmp_path) is None


@pytest.mark.parametrize("name", ["executive-summary", "cost-burn"])
def test_summed_reports_count_a_run_whose_gaps_were_not_checked(
    runs: Path, tmp_path: Path, name: str
) -> None:
    db_path = tmp_path / "registry.db"
    conn = get_connection(db_path)
    try:
        init_schema(conn)
        ensure_runs_cache(conn)
        build_runs_index(runs, conn)
    finally:
        conn.close()
    # Indexed, then damaged: the run stays in the totals.
    (runs / WHOLE / "capsule.yaml").write_text("wire_capture: [", encoding="utf-8")

    body = _client(runs, db_path).get(f"/api/reports/{name}", headers=HEADERS).json()

    assert [row["capture_gaps_unchecked_runs"] for row in body["rows"]] == [1]
    assert [row["runs_with_capture_gaps"] for row in body["rows"]] == [2]


@pytest.mark.parametrize("cut", [False, True], ids=["streamed", "truncated"])
def test_the_gap_column_is_appended_after_the_seal_column(
    runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: bool
) -> None:
    # A consumer reading the CSV by position keeps finding seal_invalid where it was.
    monkeypatch.setattr(reports, "run_history_truncation", lambda *_args: cut)

    csv = _client(runs, tmp_path / "registry.db").get(
        "/api/reports/run-history?format=csv", headers=HEADERS
    ).text

    assert csv.splitlines()[0].split(",")[-2:] == ["seal_invalid", "capture_gaps"]


def test_the_table_lists_the_seal_column_first(runs: Path) -> None:
    (runs / GAP / ".seal").write_text("not a seal", encoding="utf-8")

    columns, _rows = reports.report_run_history(runs)

    assert columns[-2:] == ["seal_invalid", "capture_gaps"]


def _indexed(runs: Path, tmp_path: Path) -> Path:
    db_path = tmp_path / "registry.db"
    conn = get_connection(db_path)
    try:
        init_schema(conn)
        ensure_runs_cache(conn)
        build_runs_index(runs, conn)
    finally:
        conn.close()
    return db_path


def _damage(runs: Path, run_id: str) -> None:
    """Indexed, then unreadable: the run stays listed and counted."""
    (runs / run_id / "capsule.yaml").write_text("wire_capture: [", encoding="utf-8")


@pytest.mark.parametrize("path,key", [("/api/runs", "runs"), ("/api/runs/search", "items")])
def test_run_lists_say_when_a_run_was_not_checked(
    runs: Path, tmp_path: Path, path: str, key: str
) -> None:
    db_path = _indexed(runs, tmp_path)
    _damage(runs, WHOLE)

    body = _client(runs, db_path).get(path, headers=HEADERS).json()

    assert _gaps(body[key])[WHOLE] == {"manifest": "not-checked"}


def test_run_history_says_when_a_run_was_not_checked(runs: Path, tmp_path: Path) -> None:
    db_path = _indexed(runs, tmp_path)
    _damage(runs, WHOLE)

    body = _client(runs, db_path).get("/api/reports/run-history", headers=HEADERS).json()

    assert _gaps(body["rows"])[WHOLE] == "manifest=not-checked"


@pytest.mark.parametrize("path", ["/api/analytics/summary", "/api/cost/report"])
def test_totals_say_how_many_runs_they_may_not_cover(
    runs: Path, tmp_path: Path, path: str
) -> None:
    db_path = _indexed(runs, tmp_path)
    client = _client(runs, db_path)

    body = client.get(path, headers=HEADERS).json()

    assert body["runs_with_capture_gaps"] == 2
    assert "capture_gaps_unchecked_runs" not in body

    _damage(runs, WHOLE)  # the verdict kept for a manifest is not reused once it changes

    body = client.get(path, headers=HEADERS).json()

    assert body["runs_with_capture_gaps"] == 2
    assert body["capture_gaps_unchecked_runs"] == 1


@pytest.mark.parametrize("path", ["/api/analytics/summary", "/api/cost/report"])
def test_totals_of_whole_runs_are_unchanged(tmp_path: Path, path: str) -> None:
    base = tmp_path / "whole"
    _capsule(base, WHOLE, 1, metadata={"wire_capture": "installed"})

    body = _client(base, _indexed(base, tmp_path)).get(path, headers=HEADERS).json()

    assert "runs_with_capture_gaps" not in body
    assert "capture_gaps_unchecked_runs" not in body


@pytest.mark.parametrize(
    "text",
    [
        "",
        "run_id: r\nstatus: success\n",
        "assets_ref: assets.jsonl\nmetadata:\n  wire_capture: installed\n",
        "command: [unterminated",
        "not a manifest\n",
    ],
    ids=["empty", "cut-before-the-counts", "cut-after-a-whole-state", "malformed", "not-a-mapping"],
)
def test_a_cut_manifest_without_a_gap_is_not_answered_as_without_gaps(
    tmp_path: Path, text: str
) -> None:
    (tmp_path / "capsule.yaml").write_text(text, encoding="utf-8")

    assert capsule_capture_gaps(tmp_path) is None


@pytest.mark.parametrize(
    "text",
    [
        "run_id: r\nstatus: success\ntool_call_count: 0\n",
        '{"run_id": "r", "tool_call_count": 0}',
        '{\n  "run_id": "r",\n  "tool_call_count": 0\n}',
    ],
    ids=["yaml", "json", "indented-json"],
)
def test_a_complete_manifest_without_a_gap_has_none(tmp_path: Path, text: str) -> None:
    (tmp_path / "capsule.yaml").write_text(text, encoding="utf-8")

    assert capsule_capture_gaps(tmp_path) == {}


@pytest.mark.parametrize(
    ("lost", "gap"),
    [
        ("model-calls.jsonl=2", True),
        ("file_events.jsonl=1, tool-calls.jsonl=1", True),
        ("none", True),
        ("file_events.jsonl=1", False),
    ],
)
def test_an_unwritten_health_report_is_a_call_gap_unless_the_calls_are_whole(
    tmp_path: Path, lost: str, gap: bool
) -> None:
    note = f"capture-health.json could not be written (OSError); dropped events: {lost}"
    _capsule(tmp_path, GAP, 1, metadata={"capture_health_not_written": note})

    expected = {"capture_health": "not-written"} if gap else {}
    assert capsule_capture_gaps(tmp_path / GAP) == expected
    assert call_gap_text(expected) == ("capture_health=not-written" if gap else None)
