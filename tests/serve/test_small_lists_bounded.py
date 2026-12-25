"""Reports over logs, saved views, dashboards, holds and the background graph ingest.

Each reads a bounded part and says when something is left out.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.kg.isolated import IsolatedKG  # noqa: E402
from novafabric.serve import audit, capsule_loader, reports  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.routers import alerts, dashboards, holds, saved_views  # noqa: E402

TOKEN = "small-lists-" + "token-0123456789abcdefABCDEF"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_SERVER_ALLOWED_HOSTS", "127.0.0.1")
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(tmp_path / "alerts-audit.jsonl"))
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(tmp_path / "events.jsonl"))
    (tmp_path / "runs").mkdir()
    return tmp_path


def _client(home: Path, **options: Any) -> TestClient:
    app = create_app(
        token=TOKEN,
        capsule_dir=home / "runs",
        db_path=home / "registry.db",
        static_dir=None,
        **options,
    )
    return TestClient(app, base_url="http://127.0.0.1")


def _events(home: Path, days: range) -> None:
    with (home / "events.jsonl").open("a", encoding="utf-8") as log:
        for day in days:
            event = {
                "type": "ops.quota.breached",
                "event_id": f"e{day}",
                "occurred_at": f"2026-12-{day:02d}T10:00:00Z",
            }
            log.write(json.dumps(event) + "\n")


def _report(client: TestClient, name: str, **query: str) -> Any:
    return client.get(f"/api/reports/{name}", params=query, headers=AUTH)


def test_a_cut_alert_digest_says_so(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _events(home, range(1, 5))
    client = _client(home)
    limited = reports.report_alert_digest

    def with_limit(most: int) -> None:
        monkeypatch.setattr(
            reports, "report_alert_digest", lambda *a, **k: limited(*a, limit=most, **k)
        )

    with_limit(4)
    whole = _report(client, "alert-digest").json()
    assert whole["count"] == 4 and "truncated" not in whole

    with_limit(3)
    cut = _report(client, "alert-digest").json()
    assert (cut["count"], cut["truncated"]) == (3, True)
    assert any("Older alerts of this period are missing" in note for note in cut["notes"])
    csv = _report(client, "alert-digest", format="csv")
    assert 'filename="alert-digest-partial.csv"' in csv.headers["content-disposition"]
    assert csv.headers["x-nova-report-truncated"] == "true"
    assert csv.headers["x-nova-report-rows"] == str(len(csv.text.splitlines()) - 1)
    exported = client.get("/api/reports/alert-digest/export", headers=AUTH)
    assert "Older alerts of this period are missing" in exported.text
    # What was left out is older than this period, so its list is whole.
    recent = _report(client, "alert-digest", **{"from": "2026-12-03"}).json()
    assert recent["count"] == 2 and "truncated" not in recent


def test_a_last_alert_without_a_date_does_not_hide_the_cut(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _events(home, range(1, 5))
    undated = {"type": "ops.quota.breached", "event_id": "undated", "occurred_at": "soon"}
    with (home / "events.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(undated).replace('"soon"', '""') + "\n")
    _events(home, range(5, 6))
    limited = reports.report_alert_digest
    monkeypatch.setattr(
        reports, "report_alert_digest", lambda *a, **k: limited(*a, limit=1, **k)
    )
    cut = _report(_client(home), "alert-digest", **{"from": "2026-12-01"}).json()
    assert (cut["count"], cut.get("truncated")) == (1, True)


def test_an_alert_log_is_read_back_to_the_byte_limit(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _events(home, range(1, 3))
    with (home / "events.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"type": "run.finished", "pad": "x" * 2_000}) + "\n")
    monkeypatch.setattr(alerts, "MAX_ALERT_SCAN_BYTES", 1_000)
    cut = _report(_client(home), "alert-digest").json()
    assert (cut["count"], cut["truncated"]) == (0, True)


def test_a_cut_dashboard_audit_says_so_and_the_audit_view_pages_on(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = home / "home" / "dashboard-audit.jsonl"
    log.parent.mkdir(exist_ok=True)
    actions = ["rare", *["common"] * 20]
    log.write_text("".join(json.dumps({"action": a, "ts": "t"}) + "\n" for a in actions))
    client = _client(home)
    whole = _report(client, "dashboard-audit").json()
    assert whole["count"] == 21 and "truncated" not in whole and "notes" not in whole

    monkeypatch.setattr(reports, "DASHBOARD_AUDIT_LIMIT", 20)
    cut = _report(client, "dashboard-audit").json()
    assert (cut["count"], cut["truncated"]) == (20, True)
    assert "Older ones exist" in cut["notes"][0]

    # A filter that matches nothing for long stops at the byte limit; the cursor goes on.
    monkeypatch.setattr(audit, "MAX_AUDIT_SCAN_BYTES", 200)
    rare = _report(client, "dashboard-audit", action="rare").json()
    assert (rare["count"], rare["truncated"]) == (0, True)
    cursor, pages, found = None, 0, []
    while cursor is not None or not pages:
        query = {"action": "rare", **({} if cursor is None else {"cursor": cursor})}
        page = client.get("/api/audit", params=query, headers=AUTH).json()
        found += page["entries"]
        cursor, pages = page["next_cursor"], pages + 1
        assert pages < 20
    assert [entry["action"] for entry in found] == ["rare"] and pages > 1


def test_an_audit_entry_over_the_read_limit_has_a_placeholder(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = home / "home" / "dashboard-audit.jsonl"
    log.parent.mkdir(exist_ok=True)
    old, huge, new = ({"action": "old"}, {"action": "huge", "x": "x" * 1_000}, {"action": "new"})
    lines = [json.dumps(entry) + "\n" for entry in (old, huge, new)]
    log.write_text("".join(lines), encoding="utf-8")
    monkeypatch.setattr(audit, "MAX_AUDIT_SCAN_BYTES", 300)
    client, cursor, found = _client(home), None, []
    for _ in range(10):
        query = {} if cursor is None else {"cursor": cursor}
        page = client.get("/api/audit", params=query, headers=AUTH).json()
        found += page["entries"]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert cursor is None and [e["action"] for e in found[::2]] == ["new", "old"], found
    placeholder = found[1]
    assert (placeholder["offset"], placeholder["size"]) == (len(lines[0]), len(lines[1]) - 1)
    assert placeholder["too_large"] is True and "too large to show" in placeholder["action"]
    # Its action is not known, so a filter does not hide it.
    end = len(lines[0]) + len(lines[1])
    page = client.get("/api/audit", params={"cursor": end, "action": "old"}, headers=AUTH).json()
    assert page["entries"] == [placeholder]


def test_a_long_text_of_a_request_is_cut_in_the_audit_record(home: Path) -> None:
    whole, long = "w" * audit.MAX_FIELD_CHARS, "x" * (audit.MAX_FIELD_CHARS + 1)
    fields: dict[str, Any] = {"cli_equivalent": long, "actor_token_fp": "fp", "error": long}
    audit.append(action="a", args={"q": whole, "deep": [{"q": long}]}, **fields)
    (entry,) = _client(home).get("/api/audit", headers=AUTH).json()["entries"]
    assert entry["args"]["q"] == whole
    for text in (entry["args"]["deep"][0]["q"], entry["cli_equivalent"], entry["error"]):
        note = f"[cut: the first {len(whole):,} of {len(long):,} characters]"
        assert len(text) < len(whole) + 100 and text.endswith(note)


def test_saved_views_are_listed_up_to_the_limit(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(home)
    client = _client(home)
    for name in ("one", "three", "two"):
        saved = client.post("/api/views", json={"name": name}, headers=AUTH)
        assert saved.status_code == 200, saved.text
    monkeypatch.setattr(saved_views, "MAX_LISTED_ROWS", 3)
    whole = client.get("/api/views", headers=AUTH).json()
    assert (len(whole["views"]), whole["truncated"], whole["warnings"]) == (3, False, [])
    monkeypatch.setattr(saved_views, "MAX_LISTED_ROWS", 2)
    cut = client.get("/api/views", headers=AUTH).json()
    assert ([v["name"] for v in cut["views"]], cut["truncated"]) == (["one", "three"], True)
    assert "first 2 of 3" in cut["warnings"][-1]


def test_a_view_file_over_the_size_limit_is_named_and_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.views import store

    (tmp_path / "big.yaml").write_text("x" * 101, encoding="utf-8")
    monkeypatch.setattr(store, "MAX_VIEW_BYTES", 100)
    views, warnings = store.list_views(tmp_path)
    assert views == [] and "size limit" in warnings[0]


def test_dashboards_are_listed_up_to_the_limit(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = home / "home" / "dashboards"
    root.mkdir(parents=True)
    for name in ("a", "b", "c"):
        widget = {
            "$novafabricWidget": True,
            "version": 1,
            "id": name,
            "title": name,
            "query": {"select": ["count()"]},
            "presentation": {"chart": "table"},
        }
        (root / f"{name}.widget.json").write_text(json.dumps(widget), encoding="utf-8")
    client = _client(home)
    monkeypatch.setattr(dashboards, "MAX_LISTED_ROWS", 3)
    whole = client.get("/api/dashboards", headers=AUTH).json()
    assert len(whole["widgets"]) == 3 and whole["truncated"] is False
    assert "truncated_reasons" not in whole
    monkeypatch.setattr(dashboards, "MAX_LISTED_ROWS", 2)
    cut = client.get("/api/dashboards", headers=AUTH).json()
    assert [w["id"] for w in cut["widgets"]] == ["a", "b"] and cut["truncated"] is True
    assert "first 2 of 3 widget files" in cut["truncated_reasons"][0]


def test_hold_ledgers_over_the_limit_are_refused_and_no_hold_is_lost(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.retention.holds import active_holds, place_hold

    for reason in ("one", "two"):
        place_hold("reg", reason, None, actor="test")
    size = sum(len(json.dumps(hold.as_dict())) for hold in active_holds("reg"))
    client = _client(home)
    monkeypatch.setattr(holds, "MAX_LEDGER_BYTES", size)
    assert client.get("/api/holds", headers=AUTH).json()["total_active"] == 2
    monkeypatch.setattr(holds, "MAX_LEDGER_BYTES", size - 1)
    over = client.get("/api/holds", headers=AUTH)
    assert over.status_code == 413 and "stays in force" in over.json()["detail"]
    assert len(active_holds("reg")) == 2


def test_a_long_reason_is_refused_and_an_old_one_is_listed_cut(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.retention.holds import MAX_REASON_CHARS, active_holds, place_hold

    client = _client(home)
    longest = "r" * MAX_REASON_CHARS
    for reason, status in ((longest, 200), (longest + "r", 400)):
        body = {"registry": "reg", "reason": reason}
        placed = client.post("/api/holds", json=body, headers=AUTH)
        assert placed.status_code == status, placed.text[:300]
    assert "at most 4,000 characters" in placed.json()["detail"]
    for _ in range(2):  # placed before there was a limit
        place_hold("reg", "s" * 50_000, None, actor="test")
    monkeypatch.setattr(holds, "MAX_LEDGER_BYTES", 20_000)
    listed = client.get("/api/holds", headers=AUTH)
    assert listed.status_code == 200, listed.text
    reasons = [hold["reason"] for hold in listed.json()["registries"][0]["holds"]]
    assert reasons[0] == longest and len(reasons) == 3
    assert reasons[1].endswith("[cut: the first 4,000 of 50,000 characters]")
    assert {len(hold.reason) for hold in active_holds("reg")} == {4_000, 50_000}


def test_the_background_graph_ingest_takes_a_batch_at_a_time_off_the_event_loop(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = json.dumps({"event_type": "ModelCallCompleted"}) + "\n"
    for number in range(401):
        cdir = home / "runs" / f"r{number:03d}"
        cdir.mkdir()
        (cdir / "capsule.yaml").write_text(f"run_id: r{number:03d}\n", encoding="utf-8")
        (cdir / "model-calls.jsonl").write_text(line, encoding="utf-8")
    (home / "runs" / "r000" / "model-calls.jsonl").write_text(line * 200, encoding="utf-8")
    store = home / "runs" / ".nova" / "kg" / "nova_kg.kuzu"
    store.parent.mkdir(parents=True)
    store.touch()
    monkeypatch.setenv("NOVA_KG_INGEST_INTERVAL", "0.05")
    batches: list[list[str]] = []
    threads: list[int] = []

    def call(self: IsolatedKG, db_path: Any, op: str, args: Any = None) -> Any:
        if op != "ingest":
            return {}
        batches.append([Path(d).name for d in args["dirs"]])
        done = {"tampered": 0, "ingested": 1, "skipped": 0, "written": 1}
        items = [{"dir": d, "result": done} for d in args["dirs"]]
        return {"items": items, "stopped": False}

    listed = capsule_loader.discover_capsule_dirs

    def noted(base: Path) -> list[Path]:
        threads.append(threading.get_ident())
        return listed(base)

    monkeypatch.setattr(IsolatedKG, "call", call)
    monkeypatch.setattr("novafabric.serve.app.discover_capsule_dirs", noted)
    loop_threads: list[int] = []

    async def ident() -> None:
        loop_threads.append(threading.get_ident())

    with _client(home, loopback_bind=False, max_diff_bytes=5_000) as client:
        assert client.portal is not None
        client.portal.call(ident)
        deadline = time.monotonic() + 60
        while sum(map(len, batches)) < 400 and time.monotonic() < deadline:
            time.sleep(0.05)
    ingested = [name for batch in batches for name in batch]
    assert sorted(ingested) == [f"r{n:03d}" for n in range(1, 401)]  # r000 is over the limit
    assert max(map(len, batches)) <= 200
    assert threads and loop_threads[0] not in threads
