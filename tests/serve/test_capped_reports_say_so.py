"""A report that stops at a limit says so in JSON, in the CSV answer and in the export."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.audit import AuditEventType, AuditLog  # noqa: E402
from novafabric.registry.runs_cache import ensure_runs_cache, upsert_run  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve import audit, reports  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.report_registry import REPORTS  # noqa: E402

TOKEN = "capped-" + "token-0123456789abcdefABCDEF"
DAY = "2026-07-{:02}T10:00:00+00:00"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVA_ALERTS_WEBHOOK", "https://alerts.invalid/hook")
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(tmp_path / "alerts.jsonl"))
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(tmp_path / "events.jsonl"))
    monkeypatch.setenv(audit.AUDIT_ENV, str(tmp_path / "dashboard-audit.jsonl"))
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


def _emit(path: Path, *days: int) -> None:
    with path.open("a", encoding="utf-8") as log:
        for day in days:
            event = {"type": "ops.quota.breached", "event_id": f"E{day}"}
            log.write(json.dumps({**event, "occurred_at": DAY.format(day)}) + "\n")


def _says_cut(client: TestClient, report: str, rows: int, **params: str) -> None:
    url = f"/api/reports/{report}"
    body = client.get(url, params=params).json()
    assert (body["count"], len(body["rows"]), body["truncated"]) == (rows, rows, True)
    assert any("Only the newest" in note for note in body["notes"])
    file = client.get(url, params={**params, "format": "csv"})
    assert f"{report}-partial.csv" in file.headers["content-disposition"]
    assert file.headers["x-nova-report-truncated"] == "true"
    assert file.headers["x-nova-report-rows"] == str(rows)
    assert len(list(csv.reader(io.StringIO(file.text)))) == rows + 1
    assert "Only the newest" in client.get(f"{url}/export", params=params).text


def _is_whole(client: TestClient, report: str, rows: int, **params: str) -> None:
    url = f"/api/reports/{report}"
    assert set(client.get(url, params=params).json()) == {"columns", "rows", "count"}
    assert client.get(url, params=params).json()["count"] == rows
    file = client.get(url, params={**params, "format": "csv"})
    assert f'filename="{report}.csv"' in file.headers["content-disposition"]
    assert "x-nova-report-truncated" not in file.headers
    assert "Only the newest" not in client.get(f"{url}/export", params=params).text


def test_the_dashboard_audit_says_it_is_cut(client: TestClient, tmp_path: Path) -> None:
    most = reports.DASHBOARD_AUDIT_LIMIT
    lines = [json.dumps({"action": name}) for name in ("other", *["a"] * most)]
    (tmp_path / "dashboard-audit.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _is_whole(client, "dashboard-audit", most, action="a")  # exactly at the limit
    _says_cut(client, "dashboard-audit", most)


def test_an_alert_digest_says_it_is_cut(client: TestClient, tmp_path: Path) -> None:
    most = reports.ALERT_DIGEST_LIMIT
    log = tmp_path / "events.jsonl"
    _emit(log, 1)
    _emit(log, *[2] * (most - 2))
    _emit(log, 3)
    _is_whole(client, "alert-digest", most)
    _emit(log, 4)
    _says_cut(client, "alert-digest", most)
    # The entry left out is before the period asked for: nothing is missing.
    _is_whole(client, "alert-digest", 2, **{"from": "2026-07-03"})
    # The dates leave no row of those read, which must not say "no alert that day".
    _says_cut(client, "alert-digest", 0, to="2026-07-01T23:00:00+00:00")


def test_two_alert_logs_within_the_limit_that_are_over_it_together(
    client: TestClient, tmp_path: Path
) -> None:
    most = reports.ALERT_DIGEST_LIMIT
    _emit(tmp_path / "events.jsonl", *[1] * (most - 1))
    for name in ("D1", "D2"):
        AuditLog(tmp_path / "alerts.jsonl").append(
            event_type=AuditEventType.ALERT_DELIVERY,
            actor="alert-router",
            resource_id=name,
            details={"event_id": name, "outcome": "delivered"},
        )
    _says_cut(client, "alert-digest", most)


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


def test_a_run_history_export_says_it_is_cut_and_filters_before_the_limit(
    client: TestClient, tmp_path: Path
) -> None:
    _index(tmp_path / "registry.db", 4)
    spec_rows = reports.report_run_history(
        tmp_path / "runs", db_path=tmp_path / "registry.db", agent="old-agent", limit=2
    )[1]
    assert [row["run_id"] for row in spec_rows] == ["r0"]  # older than the newest two

    spec = REPORTS["run-history"]
    assert spec.max_rows == reports.MAX_REPORT_ROWS
    _cols, rows, notes, cut = replace(spec, max_rows=3).rows_and_notes(
        tmp_path / "runs", tmp_path / "registry.db", {}
    )
    assert (len(rows), cut) == (3, True) and "Only the newest 3 rows" in notes[0]
    assert replace(spec, max_rows=4).rows_and_notes(
        tmp_path / "runs", tmp_path / "registry.db", {}
    )[2:] == ([], False)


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
