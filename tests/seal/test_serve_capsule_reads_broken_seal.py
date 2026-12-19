"""A run's file, energy, ledger and redaction reads say when its seal does not verify."""

# ruff: noqa: F811 — the imported fixtures are used as test parameters.

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.trust.ledger import _verify

from .test_replay_capsule_verifies_when_sealed import _isolated  # noqa: F401
from .test_serve_verdicts_broken_seal import (  # noqa: F401
    TAMPERS,
    answer,
    assert_flagged,
    capsule,
    client,
    edit_output,
    extra,
)


@pytest.fixture(autouse=True)
def a_proof_with_a_masked_field(monkeypatch: pytest.MonkeyPatch) -> None:
    """Captures write a redaction proof; give it one finding, before sealing."""
    from . import test_serve_verdicts_broken_seal as base

    captured = base._captured

    def with_finding(tmp_path: Path) -> Path:
        made = captured(tmp_path)
        proof = json.loads((made / "redaction-proof.json").read_text())
        proof["findings"] = [{
            "target_ref": "outputs/stdout.txt", "redaction_strategy": "mask",
            "severity": "high",
        }]
        (made / "redaction-proof.json").write_text(json.dumps(proof))
        return made

    monkeypatch.setattr(base, "_captured", with_finding)


def _urls(run_id: str) -> list[str]:
    base = f"/api/runs/{run_id}"
    return [
        f"{base}/file/capsule.yaml",
        f"{base}/file/model-calls.jsonl",
        f"{base}/file/outputs/stdout.txt",
        f"{base}/energy",
        f"{base}/ledger",
        f"{base}/redaction-proof",
        f"{base}/redaction-xray",
    ]


@pytest.mark.parametrize("tamper", TAMPERS)
def test_every_read_is_flagged(client: TestClient, capsule: Path, tamper: Any) -> None:
    tamper(capsule)

    for url in _urls(capsule.name):
        assert_flagged(answer(client, "GET", url))


def test_a_sound_capsule_is_read_without_a_flag(client: TestClient, capsule: Path) -> None:
    for url in _urls(capsule.name):
        body = answer(client, "GET", url)
        assert "seal_status" not in body and "seal_reason" not in body, url
    xray = answer(client, "GET", f"/api/runs/{capsule.name}/redaction-xray")
    assert xray["coverage"] == 1.0


def test_an_ok_ledger_is_not_ok_over_a_broken_seal(
    client: TestClient, capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        _verify, "verify_ledger",
        lambda cdir: _verify.LedgerVerdict(ok=True, exit=_verify.LedgerExit.OK),
    )
    url = f"/api/runs/{capsule.name}/ledger"
    assert answer(client, "GET", url)["ok"] is True
    edit_output(capsule)

    body = answer(client, "GET", url)

    assert (body["ok"], body["status"], body["exit_code"]) == (False, "TAMPER", 3)
    assert any("seal does not verify" in r for r in body["reasons"])


def test_the_xray_claims_no_coverage(client: TestClient, capsule: Path) -> None:
    edit_output(capsule)

    body = answer(client, "GET", f"/api/runs/{capsule.name}/redaction-xray")

    assert body["coverage"] is None
