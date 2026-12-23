"""Dashboard serve endpoints for the Accountability Spine features.

GET /api/runs/{id}/energy   (ADR-0093)
GET /api/runs/{id}/ledger   (ADR-0094)
GET /api/runs/{id}/safety-case (ADR-0095)
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterator

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("starlette")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.energy._attribution import attest_capsule, write_receipts  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

VALID_TOKEN = "test-token-spine"
H = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**H, "Authorization": f"Bearer {VALID_TOKEN}"}


@pytest.fixture
def run_id(tmp_path: Path) -> str:
    cap = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "pass"]
    ).capsule_dir
    # give the capsule one action so attribution produces a receipt
    (cap / "model-calls.jsonl").write_text(
        '{"model_call_id":"01HXAY7M5JZ8R7K4P9DPBYK2WX","model":"gpt-4"}\n'
    )
    write_receipts(cap, attest_capsule(cap, rapl_base=tmp_path / "no-rapl", node_id="t"))
    return cap.name


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova-home"))
    app = create_app(
        capsule_dir=tmp_path / "runs",
        token=VALID_TOKEN,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app) as c:
        yield c


def test_energy_endpoint_returns_receipts(client, run_id):
    r = client.get(f"/api/runs/{run_id}/energy", headers=AUTH_HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert len(body["receipts"]) >= 1
    assert body["conservation"]["status"] in ("balanced", "diverged", "unmeasurable")


def test_ledger_endpoint_reports_no_checkpoint(client, run_id):
    r = client.get(f"/api/runs/{run_id}/ledger", headers=AUTH_HEADERS)
    assert r.status_code == 200
    body = r.json()
    # the capsule was never anchored → honest NO_CHECKPOINT
    assert body["status"] == "NO_CHECKPOINT"
    assert body["ok"] is False


def test_ledger_endpoint_says_what_its_ok_did_not_check(client, run_id, tmp_path):
    from novafabric.evidence.signing import LocalSigner
    from novafabric.trust.ledger._anchor import anchor_capsule

    cap = tmp_path / "runs" / run_id
    key = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    (tmp_path / "ledger.pem").write_bytes(key)
    anchor_capsule(cap, LocalSigner(tmp_path / "ledger.pem"))

    clean = client.get(f"/api/runs/{run_id}/ledger", headers=AUTH_HEADERS).json()
    (cap / "late.jsonl").write_text('{"approved":true}\n')
    added = client.get(f"/api/runs/{run_id}/ledger", headers=AUTH_HEADERS).json()

    assert clean["ok"] is True and added["ok"] is True
    assert any("signature NOT VERIFIED" in r for r in clean["reasons"])
    assert not any("not covered" in r for r in clean["reasons"])
    assert any("not covered" in r and "late.jsonl" in r for r in added["reasons"])


def test_safety_case_endpoint_builds_tree(client, run_id):
    r = client.get(
        f"/api/runs/{run_id}/safety-case?template=clymer-generic-v0", headers=AUTH_HEADERS
    )
    assert r.status_code == 200
    body = r.json()
    assert body["template_id"] == "clymer-generic-v0"
    assert len(body["nodes"]) >= 1


def test_safety_case_endpoint_rejects_unknown_template(client, run_id):
    r = client.get(
        f"/api/runs/{run_id}/safety-case?template=does-not-exist", headers=AUTH_HEADERS
    )
    assert r.status_code == 400


def test_safety_case_endpoint_is_422_for_a_capsule_without_a_valid_run_id(
    client, run_id, tmp_path
):
    # review misc-1-05: the case would name no run, so it is refused, not a 500.
    (tmp_path / "runs" / run_id / "capsule.yaml").write_text("run_id: not-a-ulid\n")
    r = client.get(f"/api/runs/{run_id}/safety-case", headers=AUTH_HEADERS)
    assert r.status_code == 422
