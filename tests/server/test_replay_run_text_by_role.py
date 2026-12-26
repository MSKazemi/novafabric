"""``/v0/replays`` gives a role below ``admin`` none of the run's own text.

The rule is the one of the console read ``jobs.status``: the job's error and the
text of the run in its report are withheld below ``admin``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
jwt = pytest.importorskip("jwt")

from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jwt.algorithms import RSAAlgorithm  # noqa: E402

from novafabric.jobs import JobState, JobStore  # noqa: E402
from novafabric.server import auth as auth_mod  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import JwksCache  # noqa: E402
from novafabric.server.config import OidcConfig, ServerConfig  # noqa: E402
from novafabric.server.routes import replays  # noqa: E402

_KEY = generate_private_key(public_exponent=65537, key_size=2048)
_KID = "replay-text-kid"
RUN_TEXT = "the patient in bed four"
REPORT: dict[str, Any] = {
    "status": "aborted",
    "error": {"type": "ReplayMissError", "message": f"no response for {RUN_TEXT}"},
    "divergence_reason": f"output differs: {RUN_TEXT}",
    "fidelity": {
        "verdict": "diverged",
        "checks": [{"name": "exit_code", "equal": False, "detail": RUN_TEXT}],
    },
}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    jwk: dict[str, Any] = json.loads(RSAAlgorithm.to_jwk(_KEY.public_key()))
    jwk["kid"] = _KID

    def fetch(self: JwksCache) -> None:
        self._keys = {_KID: jwk}
        self._fetched_at = time.monotonic()

    monkeypatch.setattr(JwksCache, "_fetch", fetch)
    monkeypatch.setattr(auth_mod, "_jwks_cache", None)
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    cfg = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        oidc=OidcConfig(issuer_url="https://oidc.example.com", audience="nova-server"),
    )
    with TestClient(create_app(cfg)) as c:
        yield c


def _as(role: str) -> dict[str, str]:
    now = int(time.time())
    claims = {
        "sub": f"{role}@example.com",
        "aud": "nova-server",
        "iss": "https://oidc.example.com",
        "iat": now,
        "exp": now + 3600,
        "nova_roles": [role],
    }
    token = jwt.encode(claims, _KEY, algorithm="RS256", headers={"kid": _KID})
    return {"Authorization": f"Bearer {token}"}


def _failed_job(tmp_path: Path, replay_id: str) -> str:
    """A replay that ended aborted, with its progress events still held."""
    store = JobStore(tmp_path / "jobs.db")
    store.enqueue("replay", {"run_id": "run-1", "mode": "mocked"}, job_id=replay_id)
    assert store.claim_job(replay_id, "w", lease_seconds=60) is not None
    error = f"replay aborted: ReplayMissError: no response for {RUN_TEXT}"
    store.fail(replay_id, "w", error, {"report": REPORT})
    replays._push_event(replay_id, "progress", {"message": "Replay complete.", "result": REPORT})
    replays._push_event(replay_id, "failed", {"replay_id": replay_id, "result": REPORT})
    replays._retire_events(replay_id)
    return error


def _events(client: TestClient, replay_id: str, role: str) -> list[dict[str, Any]]:
    response = client.get(f"/v0/replays/{replay_id}/events", headers=_as(role))
    assert response.status_code == 200, response.text
    return [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


@pytest.mark.parametrize("role", ["reader", "writer"])
def test_below_admin_the_job_error_is_withheld(
    client: TestClient, tmp_path: Path, role: str
) -> None:
    _failed_job(tmp_path, f"job-{role}")
    response = client.get(f"/v0/replays/job-{role}", headers=_as(role))
    assert response.status_code == 200, response.text
    body = response.json()
    assert RUN_TEXT not in response.text
    assert body["error"] == "[REDACTED]"
    assert (body["run_id"], body["mode"], body["status"]) == ("run-1", "mocked", "failed")


@pytest.mark.parametrize("role", ["reader", "writer"])
def test_below_admin_the_events_send_no_run_text(
    client: TestClient, tmp_path: Path, role: str
) -> None:
    _failed_job(tmp_path, f"events-{role}")
    events = _events(client, f"events-{role}", role)
    assert RUN_TEXT not in json.dumps(events)
    assert [e["event"] for e in events] == ["progress", "failed", "failed"]
    report = events[1]["result"]
    assert report["status"] == "aborted"
    assert report["error"] == {"type": "ReplayMissError", "message": "[REDACTED]"}
    assert report["divergence_reason"] == "[REDACTED]"
    assert report["fidelity"]["verdict"] == "diverged"
    assert events[0]["message"] == "Replay complete."


def test_admin_gets_the_error_and_the_report_as_stored(
    client: TestClient, tmp_path: Path
) -> None:
    error = _failed_job(tmp_path, "job-admin")
    body = client.get("/v0/replays/job-admin", headers=_as("admin")).json()
    assert body["error"] == error
    events = _events(client, "job-admin", "admin")
    assert events[0]["result"] == REPORT
    assert events[1]["result"] == REPORT


def test_an_event_kept_for_a_reader_is_unchanged_for_admin(
    client: TestClient, tmp_path: Path
) -> None:
    # The log is shared by every stream: filtering one must not rewrite it.
    _failed_job(tmp_path, "shared-log")
    _events(client, "shared-log", "reader")
    assert _events(client, "shared-log", "admin")[1]["result"] == REPORT


def _no_role_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registry read that the ``admin`` question needs, for a writer, fails."""
    from novafabric.server import workspace_store

    def fail(**_: object) -> bool:
        raise OSError("registry unavailable")

    monkeypatch.setattr(workspace_store, "feature_in_use", fail)


def test_a_failed_role_lookup_schedules_nothing(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = tmp_path / "capsules" / "run-1"
    run.mkdir(parents=True)
    (run / "capsule.yaml").write_text("schema_version: '0.2'\nrun_id: run-1\n")
    _no_role_bindings(monkeypatch)
    response = client.post(
        "/v0/replays", json={"run_id": "run-1", "mode": "dry_run"}, headers=_as("writer")
    )
    assert response.status_code == 503, response.text
    assert JobStore(tmp_path / "jobs.db").list_jobs() == []


def test_a_failed_role_lookup_cancels_nothing(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JobStore(tmp_path / "jobs.db")
    store.enqueue("replay", {"run_id": "run-1", "mode": "mocked"}, job_id="waiting")
    _no_role_bindings(monkeypatch)
    response = client.delete("/v0/replays/waiting", headers=_as("writer"))
    assert response.status_code == 503, response.text
    assert store.get("waiting").state is JobState.QUEUED
