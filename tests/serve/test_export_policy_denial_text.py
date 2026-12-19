"""What a user is told when the export policy denies a cart export.

A rule id and a sentence of ours, from a fixed set. The decision's own reason, which can
carry a path or anything an operator's Rego writes, goes to the server log only.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.policy import (  # noqa: E402
    FailClosedEngine,
    NoopEngine,
    OpaEngine,
    OpaSandboxError,
    PolicyInput,
    PolicyResource,
    PolicySubject,
    _opa_engine,
    _opa_sandbox,
    get_policy_engine,
)
from novafabric.policy._denial import public_denial  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "policy-denial-token-0123456789"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}


def _input(action: str = "evidence_export") -> PolicyInput:
    return PolicyInput(
        action=action,
        subject=PolicySubject(user="u"),
        resource=PolicyResource(kind="capsule", ref="r"),
    )


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, str]:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "dashboard.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(home / "evidence"))
    runs = tmp_path / "runs"
    capsule = CaptureOrchestrator(base_dir=runs).run(command=[sys.executable, "-c", "pass"])
    app = create_app(token=TOKEN, capsule_dir=runs, db_path=tmp_path / "registry.db")
    return TestClient(app), capsule.capsule_dir.name


def _export(client: TestClient, run_id: str) -> Any:
    item = {
        "kind": "run",
        "ref": run_id,
        "added_at": "2026-10-02T10:00:00Z",
        "added_by": "a",
        "added_from": "?tab=runs",
    }
    return client.post(
        "/api/evidence/cart/export", headers=HEADERS, json={"items": [item], "confirmed": True}
    )


def test_a_denial_shows_the_rule_text_without_the_path_in_its_reason(
    client: tuple[TestClient, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A configured policy and no opa: the engine's own reason names the bundle path.
    bundle = tmp_path / "operator-policies"
    monkeypatch.setenv("NOVAFABRIC_POLICY_BUNDLE_PATH", str(bundle))
    monkeypatch.setattr("shutil.which", lambda name: None)

    with caplog.at_level(logging.WARNING), pytest.warns(UserWarning):
        r = _export(client[0], client[1])

    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert "[policy.engine_missing]" in detail
    assert "opa is not installed" in detail
    assert str(tmp_path) not in r.text
    assert str(bundle) in caplog.text


@pytest.mark.parametrize(
    "reason",
    [
        "capsule holds /srv/nova/runs/01ABC/inputs/key.pem",
        "user alice@example.org may not export symlink inputs/stolen",
        "",
    ],
)
def test_an_operators_reason_is_never_quoted(
    client: tuple[TestClient, str], monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    monkeypatch.setattr(
        "novafabric.evidence.bundle.get_policy_engine", lambda: FailClosedEngine(reason)
    )

    r = _export(client[0], client[1])

    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert detail.startswith(
        "policy denied export [policy.denied]: the export policy refused this export"
    )
    assert "/srv/" not in detail and "alice" not in detail and "stolen" not in detail


def test_each_engine_reason_has_its_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rule(reason: str) -> str:
        return public_denial(reason).split("]")[0].lstrip("[")

    assert rule(NoopEngine().evaluate(_input("replay_attestation")).reason) == (
        "policy.engine_missing"
    )

    monkeypatch.setenv("NOVAFABRIC_POLICY_BUNDLE_PATH", str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.warns(UserWarning):
        engine = get_policy_engine()
    assert rule(engine.evaluate(_input()).reason) == "policy.engine_missing"

    opa = OpaEngine(tmp_path)

    def _no_sandbox() -> None:
        raise OpaSandboxError("no capabilities")

    monkeypatch.setattr(_opa_sandbox, "prepare", _no_sandbox)
    assert rule(opa.evaluate(_input()).reason) == "policy.engine_error"

    monkeypatch.setattr(_opa_sandbox, "prepare", lambda: object())

    def _answers(returncode: int, stdout: str) -> None:
        done = subprocess.CompletedProcess(["opa"], returncode, stdout, "boom")
        monkeypatch.setattr(_opa_engine, "run_opa", lambda *a, **k: done)

    _answers(1, "")
    assert rule(opa.evaluate(_input()).reason) == "policy.engine_error"
    _answers(0, "not json")
    assert rule(opa.evaluate(_input()).reason) == "policy.engine_error"
    _answers(0, json.dumps({"result": [{"expressions": [{"value": "yes"}]}]}))
    assert rule(opa.evaluate(_input()).reason) == "policy.not_boolean"

    def _slow(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("opa", 1)

    monkeypatch.setattr(_opa_engine, "run_opa", _slow)
    assert rule(opa.evaluate(_input()).reason) == "policy.timeout"


def test_a_single_run_export_refusal_is_a_403_with_the_same_fixed_text(
    client: tuple[TestClient, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "novafabric.evidence.bundle.get_policy_engine",
        lambda: FailClosedEngine("capsule holds /srv/nova/runs/key.pem"),
    )

    r = client[0].post(f"/api/evidence/{client[1]}", headers=HEADERS, json={"confirmed": True})

    assert r.status_code == 403, r.text
    assert "policy denied export [policy.denied]" in r.json()["detail"]
    assert "/srv/" not in r.text and str(tmp_path) not in r.text
