"""``POST /api/runs/{run_id}/redact``: one scan per capsule, off the event loop, no stray fields.

The scan reads and rewrites every file of a run. Run inline it held every other request for as
long as a large run took, and two requests for one capsule could scan and rewrite it at once.
The body also ignored a field it did not know, so a client asking for a ``dry_run`` got a real,
in-place redaction.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture import secrets  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
SECRET_LINE = json.dumps({"k": "AKIA" + "ABCDEFGHIJKLMNOP"}) + "\n"


def _make(tmp_path: Path, run_id: str = "run-1") -> tuple[Path, Path]:
    cap = tmp_path / "runs" / run_id
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    (cap / "trace.jsonl").write_text(SECRET_LINE)
    return cap, tmp_path / "registry.db"


def _client(cap: Path, db: Path) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=cap.parent, db_path=db, static_dir=None)
    return TestClient(app)


@pytest.fixture
def slow_scan(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Make the scan wait for the test; count the scans that start and run at once."""
    state: dict[str, Any] = {
        "entered": threading.Event(),
        "release": threading.Event(),
        "started": 0,
        "running": 0,
        "most_running": 0,
        "lock": threading.Lock(),
    }
    real = secrets.SecretScannerV0.scan_and_redact

    def scan(self: Any) -> dict[str, Any]:
        with state["lock"]:
            state["started"] += 1
            state["running"] += 1
            state["most_running"] = max(state["most_running"], state["running"])
        state["entered"].set()
        try:
            assert state["release"].wait(30), "the test never released the scan"
            return real(self)  # type: ignore[no-any-return]
        finally:
            with state["lock"]:
                state["running"] -= 1

    monkeypatch.setattr(secrets.SecretScannerV0, "scan_and_redact", scan)
    yield state
    state["release"].set()


def _post_in_thread(client: TestClient, run_id: str, out: list[Any]) -> threading.Thread:
    def go() -> None:
        out.append(
            client.post(f"/api/runs/{run_id}/redact", headers=HEADERS, json={"confirmed": True})
        )

    thread = threading.Thread(target=go)
    thread.start()
    return thread


def test_other_requests_are_answered_while_a_scan_runs(
    tmp_path: Path, slow_scan: dict[str, Any]
) -> None:
    cap, db = _make(tmp_path)
    with _client(cap, db) as client:
        out: list[Any] = []
        thread = _post_in_thread(client, "run-1", out)
        assert slow_scan["entered"].wait(30)
        # The scan is held; a request that needs the event loop is still answered.
        assert client.get("/api/health", headers=HEADERS).status_code == 200
        assert out == []
        slow_scan["release"].set()
        thread.join(30)
    assert out[0].status_code == 200, out[0].text


def test_a_second_redaction_of_one_capsule_is_refused_while_the_first_runs(
    tmp_path: Path, slow_scan: dict[str, Any]
) -> None:
    cap, db = _make(tmp_path)
    with _client(cap, db) as client:
        first: list[Any] = []
        thread = _post_in_thread(client, "run-1", first)
        assert slow_scan["entered"].wait(30)

        second = client.post("/api/runs/run-1/redact", headers=HEADERS, json={"confirmed": True})
        assert second.status_code == 409, second.text
        assert "already" in second.json()["detail"]

        slow_scan["release"].set()
        thread.join(30)
        assert first[0].status_code == 200, first[0].text
        # The lock is released with the first scan: the next request is served.
        third = client.post("/api/runs/run-1/redact", headers=HEADERS, json={"confirmed": True})
        assert third.status_code == 200, third.text

    assert slow_scan["most_running"] == 1
    assert slow_scan["started"] == 2  # the refused request never scanned


def test_another_capsule_is_not_held_by_the_first(
    tmp_path: Path, slow_scan: dict[str, Any]
) -> None:
    cap, db = _make(tmp_path)
    other = cap.parent / "run-2"
    other.mkdir()
    (other / "capsule.yaml").write_text("run_id: run-2\n")
    (other / "trace.jsonl").write_text(SECRET_LINE)
    with _client(cap, db) as client:
        first: list[Any] = []
        thread = _post_in_thread(client, "run-1", first)
        assert slow_scan["entered"].wait(30)
        second: list[Any] = []
        thread_2 = _post_in_thread(client, "run-2", second)
        for _ in range(300):
            with slow_scan["lock"]:
                if slow_scan["most_running"] == 2:
                    break
            threading.Event().wait(0.1)
        slow_scan["release"].set()
        thread.join(30)
        thread_2.join(30)
    assert slow_scan["most_running"] == 2
    assert first[0].status_code == 200 and second[0].status_code == 200


def test_a_redaction_is_audited_and_its_proof_written(tmp_path: Path) -> None:
    cap, db = _make(tmp_path)
    with _client(cap, db) as client:
        resp = client.post("/api/runs/run-1/redact", headers=HEADERS, json={"confirmed": True})
        assert resp.status_code == 200, resp.text
        assert resp.json()["findings_count"] >= 1
        assert (cap / "redaction-proof.json").is_file()
        assert "AKIA" + "ABCDEFGHIJKLMNOP" not in (cap / "trace.jsonl").read_text()
        audit = client.get("/api/audit", headers=HEADERS)
    assert audit.status_code == 200, audit.text
    assert any(row.get("action") == "redact" for row in audit.json()["entries"]), audit.text


@pytest.mark.parametrize("extra", [{"dry_run": True}, {"confirmed_by": "me"}])
def test_an_unknown_field_is_refused_and_nothing_is_redacted(
    tmp_path: Path, extra: dict[str, Any]
) -> None:
    cap, db = _make(tmp_path)
    before = {p.name: p.read_bytes() for p in cap.iterdir()}
    with _client(cap, db) as client:
        resp = client.post(
            "/api/runs/run-1/redact", headers=HEADERS, json={"confirmed": True, **extra}
        )
    assert resp.status_code == 422, resp.text
    assert {p.name: p.read_bytes() for p in cap.iterdir()} == before
