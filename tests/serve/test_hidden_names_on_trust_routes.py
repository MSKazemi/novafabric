"""Below ``admin``, the trust radar, assurance report and alert feed name no hidden file."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from assurance_challenge import corpus  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.audit import AuditEventType, AuditLog  # noqa: E402
from novafabric.cli.main import app as cli  # noqa: E402
from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

ADMIN = "server-token-0123456789abcdef"
READ = "issued-read-token-abcdefghijklmnop"
RUN = "run-hidden"


def _headers(token: str) -> dict[str, str]:
    return {"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova"))
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    for name in ("NOVA_ALERTS_WEBHOOK", "NOVA_ALERTS_MIN_SEVERITY", "NOVA_EVENTS_LOG"):
        monkeypatch.delenv(name, raising=False)
    base = tmp_path / "capsules"
    base.mkdir()
    return base


def _client(store: Path) -> TestClient:
    app = create_app(
        token=ADMIN, capsule_dir=store, db_path=store.parent / "registry.db", static_dir=None
    )
    token_store.issue("test-read", READ, "read")
    return TestClient(app)


def _sealed_with_a_later_hidden_file(store: Path) -> None:
    home = store.parent / "nova"
    assert CliRunner().invoke(cli, ["seal", "init", "--home", str(home)]).exit_code == 0
    cap = store / RUN
    corpus.seal(cap, corpus.write(cap, corpus.files(), corpus.manifest(run_id=RUN)))
    (cap / ".env").write_text("written after sealing\n", encoding="utf-8")


@pytest.mark.parametrize("route", [f"/api/runs/{RUN}/trust-radar", f"/api/assure/{RUN}"])
def test_a_file_the_seal_does_not_cover_keeps_its_name_for_admin_only(
    store: Path, route: str
) -> None:
    _sealed_with_a_later_hidden_file(store)
    with _client(store) as client:
        full = client.get(route, headers=_headers(ADMIN)).json()
        shown = client.get(route, headers=_headers(READ)).json()

    assert full["not_covered_by_seal"] == [".env"]
    assert shown["not_covered_by_seal"] == ["(hidden file 1)"]


def test_the_alert_feed_shortens_the_directory_and_names_no_hidden_file(store: Path) -> None:
    failed = (store / "run-failed").resolve()
    AuditLog(store.parent / "audit.jsonl").append(
        event_type=AuditEventType.ALERT_DELIVERY,
        actor="alert-router",
        resource_id="EVT-H",
        details={
            "event_id": "EVT-H",
            "event_type": "ops.seal.verify_failed",
            "outcome": "delivered",
            "subject": "capsule:abc",
            "capsule_dir": str(failed),
            "first_divergence": {"path": "inputs/.env", "reason": "modified"},
        },
    )
    with _client(store) as client:
        (full,) = client.get("/api/alerts/recent", headers=_headers(ADMIN)).json()["alerts"]
        (shown,) = client.get("/api/alerts/recent", headers=_headers(READ)).json()["alerts"]

    assert full["capsule_dir"] == str(failed)
    assert full["first_divergence"]["path"] == "inputs/.env"
    assert shown["capsule_dir"] == "run-failed"
    assert shown["first_divergence"]["path"] == "inputs/(hidden file 1)"
    # The link to the run view is worked out from the recorded directory.
    assert shown["failed_run"] == full["failed_run"]
