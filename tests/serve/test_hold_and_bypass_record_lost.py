"""The hold routes and the seal bypass when an audit log cannot take their record."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.audit import AuditLog  # noqa: E402
from novafabric.retention import holds as hs  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "record-lost-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    home = tmp_path / "home" / ".novafabric"
    home.mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "dashboard-audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "chain" / "audit.jsonl"))
    capsules = tmp_path / "runs"
    capsules.mkdir()
    from _promote_capsule import make_capsule

    make_capsule("run-001", capsules)
    app = create_app(token=TOKEN, capsule_dir=capsules, static_mounted_by_caller=True)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _place(client: TestClient) -> Any:
    return client.post("/api/holds", headers=HEADERS, json={"registry": "r", "reason": "exam"})


def _release(client: TestClient, hold_id: str) -> Any:
    return client.post(f"/api/holds/{hold_id}/release", headers=HEADERS)


def _break_chain(tmp_path: Path) -> None:
    log = tmp_path / "chain" / "audit.jsonl"
    log.unlink(missing_ok=True)
    log.mkdir(parents=True)


def test_the_hold_routes_answer_503_and_change_nothing(
    client: TestClient, tmp_path: Path
) -> None:
    hold_id = _place(client).json()["hold_id"]
    _break_chain(tmp_path)
    released = _release(client, hold_id)
    assert released.status_code == 503, released.text
    assert "no hold was released" in released.json()["detail"]
    assert str(tmp_path) not in released.text
    placed = _place(client)
    assert placed.status_code == 503, placed.text
    assert "no hold was placed" in placed.json()["detail"]
    assert [h.hold_id for h in hs.active_holds("r")] == [hold_id]


def test_the_hold_routes_say_when_the_record_was_lost(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: Any, **__: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditLog, "append", full)
    placed = _place(client)
    assert placed.status_code == 200, placed.text
    assert placed.json()["audit_recorded"] is False
    released = _release(client, placed.json()["hold_id"])
    assert released.status_code == 200, released.text
    assert released.json()["released"] is True
    assert released.json()["audit_recorded"] is False


def test_a_recorded_hold_answer_has_no_audit_field(client: TestClient) -> None:
    placed = _place(client).json()
    assert "audit_recorded" not in placed
    assert "audit_recorded" not in _release(client, placed["hold_id"]).json()


@pytest.mark.parametrize("broken", ["link", "directory"])
def test_a_stored_bypass_says_when_the_dashboard_record_was_lost(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    log = tmp_path / "broken-dashboard-audit.jsonl"
    if broken == "link":
        (tmp_path / "elsewhere.jsonl").touch()
        log.symlink_to(tmp_path / "elsewhere.jsonl")
    else:
        log.mkdir()
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(log))
    from serve.test_v027_seal_bypass import LONG_REASON, _gen_key_cert

    key_pem, cert_pem = _gen_key_cert()
    res = client.post(
        "/api/seal/run-001/bypass",
        headers=HEADERS,
        json={
            "reason": LONG_REASON,
            "duration_hours": 1,
            "key_pem": key_pem,
            "cert_pem": cert_pem,
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["bypass_uuid"]
    assert res.json()["audit_recorded"] is False
