"""A log ingest that stores bodies is recorded, with counts and no content."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "server-token-0123456789abcdef"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
BODY = "user asked about their medical record"
PAYLOAD = {
    "resourceLogs": [
        {"scopeLogs": [{"logRecords": [{"body": {"stringValue": BODY}}]}]}
    ]
}


@pytest.mark.parametrize(("setting", "records"), [("1", 1), ("0", 0)])
def test_only_an_ingest_that_stores_bodies_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str, records: int
) -> None:
    audit_file = tmp_path / "dashboard-audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(audit_file))
    monkeypatch.setenv("NOVAFABRIC_OTLP_LOGS_STORE_BODY", setting)
    base = tmp_path / "capsules"
    base.mkdir()
    app = create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None)

    answer = TestClient(app).post("/api/otlp/v1/logs", json=PAYLOAD, headers=AUTH)

    assert answer.status_code == 200, answer.text
    text = audit_file.read_text(encoding="utf-8") if audit_file.exists() else ""
    entries = [json.loads(line) for line in text.splitlines()]
    stored = [e for e in entries if e["action"] == "otlp.logs.ingest.content_stored"]
    assert len(stored) == records
    assert BODY not in text
