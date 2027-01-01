"""``GET /api/holds`` cleans what somebody wrote for a credential below ``admin``."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "server-token-0123456789abcdef"
HOST = {"host": "127.0.0.1:4321"}
ADMIN = {**HOST, "Authorization": f"Bearer {TOKEN}"}
KEY = "sk-" + "proj-" + "Ab3dEf6hIj9k" * 4
PRIVATE = ["erin@example.com", KEY, "/srv/team/secret-plan"]


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    home = tmp_path / "home" / ".novafabric"
    home.mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "chain" / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)
    app = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=None)
    yield TestClient(app)


def _issued(scope: str) -> dict[str, str]:
    secret = f"issued-{scope}-" + "k" * 20
    token_store.issue(f"test-{scope}", secret, scope)
    return {**HOST, "Authorization": f"Bearer {secret}"}


def _placed(client: TestClient) -> str:
    reason = f"claim of erin@example.com, key {KEY}, see /srv/team/secret-plan/p.md"
    answer = client.post(
        "/api/holds", headers=ADMIN, json={"registry": "reg1", "reason": reason}
    )
    assert answer.status_code == 200, answer.text
    return str(answer.json()["hold_id"])


@pytest.mark.parametrize("scope", ["read", "operate"])
def test_below_admin_a_hold_reason_is_cleaned(client: TestClient, scope: str) -> None:
    hold_id = _placed(client)

    answer = client.get("/api/holds", headers=_issued(scope))

    assert answer.status_code == 200, answer.text
    for never in PRIVATE:
        assert never not in answer.text
    body = answer.json()
    assert body["total_active"] == 1
    (registry,) = body["registries"]
    (hold,) = registry["holds"]
    # What names the hold stays, so that it can still be found and released.
    assert (registry["name"], hold["hold_id"]) == ("reg1", hold_id)
    assert hold["reason"].startswith("claim of ")


def test_admin_keeps_a_hold_reason_whole(client: TestClient) -> None:
    _placed(client)

    answer = client.get("/api/holds", headers=ADMIN)

    for kept in PRIVATE:
        assert kept in answer.text
