"""The replay-attestation gate does not allow an equivalence claim on facts a caller typed.

Two boundaries: the engine used when no ``opa`` is installed (it allows other actions,
but not this one), and ``POST /api/policy/check`` (it refuses verification facts supplied
in the request body for this action; the gate builds them from the signed artifacts).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.policy import NoopEngine, PolicyInput, PolicyResource, PolicySubject


def _input(action: str, **resource: Any) -> PolicyInput:
    return PolicyInput(
        action=action,
        subject=PolicySubject(user="u"),
        resource=PolicyResource(kind="capsule", ref="r1", **resource),
    )


def test_the_noop_engine_does_not_allow_a_replay_attestation() -> None:
    decision = NoopEngine().evaluate(_input("replay_attestation"))
    assert decision.allow is False
    assert "needs one" in decision.reason


def test_the_noop_engine_keeps_allowing_the_other_actions() -> None:
    assert NoopEngine().evaluate(_input("evidence_export")).allow is True


# --- the HTTP route ---------------------------------------------------------------

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "admin-session-token-0123456789-abcdefgh"
HEADERS = {"host": "127.0.0.1:4321"}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    home = tmp_path / "home"
    (home / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / ".novafabric"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / ".novafabric" / "a.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_SERVE_TOKEN", TOKEN)
    capsules = tmp_path / "runs"
    capsules.mkdir()
    app = create_app(token=TOKEN, capsule_dir=capsules, static_mounted_by_caller=True)
    with TestClient(app) as c:
        yield c


def _post(client: TestClient, resource: dict[str, Any]) -> Any:
    token = "issued-read-token-abcdefghijklmnop"
    token_store.issue("test-read", token, "read")
    return client.post(
        "/api/policy/check",
        headers={**HEADERS, "Authorization": f"Bearer {token}"},
        json={
            "action": "replay_attestation",
            "subject": {"user": "alice", "roles": []},
            "resource": {"kind": "capsule", "ref": "r1", **resource},
            "context": {},
        },
    )


@pytest.mark.parametrize(
    "resource",
    [
        {"replay_evidence": {"signature_verified": True, "comparison_verified": True}},
        {"replay_exception": {"verified": True, "maker": "a", "checker": "b"}},
    ],
)
def test_typed_verification_facts_are_refused(client: TestClient, resource: dict[str, Any]) -> None:
    r = _post(client, {"replay_attestation": {"determinism_class": "BIT_EXACT"}, **resource})
    assert r.status_code == 422
    assert "not supplied by a caller" in r.text
