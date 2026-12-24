"""An OTLP request sent again does not change a held capsule, and a count is recorded.

The answer stays the same: the sender gets its capsules back, whatever holds them.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.audit import AuditLog, resolve_audit_log_path
from novafabric.serve.app import create_app

TOKEN = "serve-token-" + "for-hold-tests"
COUNT = "otlp.request_received_again"
BODY = json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [{
    "name": "chat", "traceId": f"{1:032x}", "spanId": f"{1:016x}",
    "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000001000000000",
    "attributes": [{"key": "gen_ai.request.model", "value": {"stringValue": "m"}}],
}]}]}]})  # fmt: skip


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVA_OTLP_SPLIT_TRACES", raising=False)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    (home / "capsules").mkdir(parents=True)
    app = create_app(token=TOKEN, capsule_dir=home / "capsules", db_path=tmp_path / "r.db")
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def capsule(client: TestClient, tmp_path: Path) -> Path:
    """The capsule of the first delivery."""
    return tmp_path / "home" / "capsules" / _post(client)["capsule_id"]


def _post(client: TestClient) -> dict[str, Any]:
    headers = {
        "Host": "127.0.0.1:4321",
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json",
    }
    response = client.post("/api/otlp/v1/traces", content=BODY, headers=headers)
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def _hold(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.retention.holds import place_hold

    place_hold("other", "case 1", actor="t")


def _worm_lock(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.storage._local_worm import LocalWormAdapter

    registry = capsule.parents[1] / "registries" / "other"
    registry.mkdir(parents=True)
    LocalWormAdapter(registry / "worm.db").put(capsule.name, b"x", retention_days=30)


def _no_audit_room(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a_file = capsule / "capsule.yaml"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(a_file / "audit.jsonl"))


def _rewrites() -> list[tuple[str, str, dict[str, object]]]:
    log = resolve_audit_log_path()
    if not log.is_file():
        return []
    return [
        (e.resource_id, e.actor, e.details)
        for e in AuditLog(log).query()
        if e.event_type.value == "capsule.rewrite"
    ]


@pytest.mark.parametrize(
    ("limit", "said"),
    [
        pytest.param(_hold, "legal hold", id="hold"),
        pytest.param(_worm_lock, "WORM lock", id="worm-lock"),
        pytest.param(_no_audit_room, "nothing was changed", id="no-audit-room"),
    ],
)
def test_a_copy_does_not_change_the_capsule(
    client: TestClient,
    capsule: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    limit: Callable[[Path, pytest.MonkeyPatch], None],
    said: str,
) -> None:
    limit(capsule, monkeypatch)
    before = (capsule / "capsule.yaml").read_bytes()
    with caplog.at_level(logging.WARNING, logger="novafabric.serve.otlp_resend"):
        again = _post(client)
    assert (again["capsule_id"], again["received_again"]) == (capsule.name, 1)
    assert (capsule / "capsule.yaml").read_bytes() == before
    assert _rewrites() == []
    assert said in caplog.text


def test_each_count_leaves_one_audit_entry(client: TestClient, capsule: Path) -> None:
    replaced = hashlib.sha256((capsule / "capsule.yaml").read_bytes()).hexdigest()
    assert _rewrites() == []
    _post(client)
    ((run, actor, details),) = _rewrites()
    assert run == capsule.name
    assert actor.startswith("serve:") and TOKEN not in actor
    assert details == {
        "command": "POST /api/otlp/v1/traces",
        "capsule_dir": str(capsule.parent),
        "completed": True,
        "run_id": yaml.safe_load((capsule / "capsule.yaml").read_text())["run_id"],
        "replaced_manifest_sha256": replaced,
        "seal_overridden": False,
    }
    _post(client)
    assert len(_rewrites()) == 2
    assert yaml.safe_load((capsule / "capsule.yaml").read_text())["metadata"][COUNT] == "2"


def test_a_count_that_was_not_audited_is_in_the_server_log(
    client: TestClient,
    capsule: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def full(self: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditLog, "append", full)
    with caplog.at_level(logging.ERROR, logger="novafabric.serve.otlp_resend"):
        assert _post(client)["received_again"] == 1
    assert '"event_type": "capsule.rewrite"' in caplog.text
    assert yaml.safe_load((capsule / "capsule.yaml").read_text())["metadata"][COUNT] == "1"
