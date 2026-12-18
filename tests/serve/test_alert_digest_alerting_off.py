"""The alert digest says when an empty result is not an all-clear (issue #276).

With no ``NOVA_ALERTS_*`` endpoint the built-in sources record no alert
(ADR-0192 D3), so the digest's JSON and HTML export carry an additive note.
With an endpoint configured they are unchanged.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import audit as serve_audit  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "testtoken"
AUTH_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for var in ("NOVA_ALERTS_WEBHOOK", "NOVA_ALERTS_MIN_SEVERITY", "NOVA_EVENTS_LOG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(tmp_path / "alerts-audit.jsonl"))
    monkeypatch.setenv(serve_audit.AUDIT_ENV, str(tmp_path / "dashboard-audit.jsonl"))


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    base = tmp_path / "capsules"
    base.mkdir()
    app = create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None)
    with TestClient(app) as c:
        yield c


def _configure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_ALERTS_WEBHOOK", "http://127.0.0.1:9/alerts")


def _digest(client: TestClient) -> dict[str, object]:
    r = client.get("/api/reports/alert-digest", headers=AUTH_HEADERS)
    assert r.status_code == 200, r.text
    body: dict[str, object] = r.json()
    return body


def _export(client: TestClient) -> tuple[str, dict[str, object]]:
    r = client.get(
        "/api/reports/alert-digest/export", params={"format": "html"}, headers=AUTH_HEADERS
    )
    assert r.status_code == 200, r.text
    found = re.search(r'id="report-data">\s*(\{.*?\})\s*</script>', r.text, re.S)
    assert found, "no embedded report data"
    return r.text, json.loads(found.group(1))


def test_json_digest_says_nothing_is_recorded_when_alerting_is_off(client: TestClient) -> None:
    body = _digest(client)
    assert body["rows"] == []
    (note,) = body["notes"]  # type: ignore[misc]
    assert "record no alert" in note
    assert "does not mean nothing failed" in note


def test_html_export_carries_the_same_note_when_alerting_is_off(client: TestClient) -> None:
    html, data = _export(client)
    (note,) = data["notes"]  # type: ignore[misc]
    assert "record no alert" in note
    assert "record no alert" in html.split('id="report-data"')[0]


def test_a_configured_server_adds_no_note(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch)
    assert set(_digest(client)) == {"columns", "rows", "count"}
    html, data = _export(client)
    assert "notes" not in data
    assert "record no alert" not in html


def test_reports_that_are_not_about_alerts_add_no_note(client: TestClient) -> None:
    r = client.get("/api/reports/dashboard-audit", headers=AUTH_HEADERS)
    assert r.status_code == 200, r.text
    assert "notes" not in r.json()
