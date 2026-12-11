"""``nova server``: a request flag is a JSON boolean, never a truthy value.

``PUT /v0/assets/{id}/promote`` read ``force`` and ``POST /v0/evidence`` read
``allow_unsafe_skips`` with ``bool(body.get(...))``. ``bool("false")`` is
``True``, so a client that sent ``"force": "false"`` got a forced promotion
past the eval gate, and ``"allow_unsafe_skips": "false"`` waived the unsafe-skip
refusal and told the policy gate the capsule had none. A non-boolean value is
now a 400 and nothing is promoted or written.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

AGENT_YAML = """
novafabric_spec_version: "0.1"
asset_type: agent
name: flag-agent
version: "1.0.0"
status: development
spec:
  model:
    provider: openai
    name: gpt-4
  tools:
    - web_search
  prompts:
    system: "You are a helpful assistant."
  policies: []
  evals:
    - basic_suite
"""

CLEAN_RUN = "01FLAG00000000000000000001"
SKIPPED_RUN = "01FLAG00000000000000000002"

#: Values a client might mean as "off" (or send by mistake) that are not JSON booleans.
NOT_BOOLEANS: list[Any] = ["false", "False", "0", "", "no", 0, 1, [], {}, ["false"]]


_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def _redaction_proof(run_id: str, unsafe_skips: list[dict[str, Any]]) -> dict[str, Any]:
    """The proof shape tests/server/test_evidence_path_confinement.py exports with."""
    from novafabric.capture._ulid import new_ulid
    from novafabric.capture.secrets import recompute_chain_hash

    return recompute_chain_hash(
        {
            "schema_version": "0.1.0",
            "proof_id": new_ulid(),
            "capsule_run_id": run_id,
            "created_at": "2026-08-06T10:00:00+00:00",
            "scanner": {
                "name": "novafabric.secrets",
                "version": "0.2.0",
                "engine": "regex",
                "engine_version": "0.2.0",
            },
            "packs": [],
            "targets": [],
            "findings_count": {
                "total": 0,
                "by_severity": {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0},
            },
            "findings": [],
            "bytes_scanned": 0,
            "bytes_redacted": 0,
            "unsafe_skips": unsafe_skips,
        }
    )


def _write_capsule(parent: Path, run_id: str, *, unsafe_skips: list[dict[str, Any]]) -> Path:
    cdir = parent / run_id
    cdir.mkdir(parents=True)
    manifest = {
        "schema_version": "0.1.0",
        "novafabric_version": "0.6.12",
        "run_id": run_id,
        "created_at": "2026-08-06T10:00:00+00:00",
        "finished_at": "2026-08-06T10:00:01+00:00",
        "duration_ms": 1000,
        "command": ["python", "-c", "print('hi')"],
        "exit_code": 0,
        "status": "success",
        "capture_mode": "cli-wrapper",
        "model_call_count": 0,
        "tool_call_count": 0,
        "mutating_tool_count": 0,
    }
    (cdir / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    (cdir / "trace.jsonl").write_text(json.dumps({"span_id": "root", "span_digest": _SPAN}) + "\n")
    for name in ("model-calls.jsonl", "tool-calls.jsonl", "assets.jsonl"):
        (cdir / name).write_text("")
    (cdir / "env.lock").write_text("{}")
    (cdir / "redaction-proof.json").write_text(
        json.dumps(_redaction_proof(run_id, unsafe_skips))
    )
    (cdir / "inputs").mkdir()
    (cdir / "outputs").mkdir()
    return cdir


@pytest.fixture(autouse=True)
def _fresh_bundle_registry() -> Any:
    from novafabric.server.routes import evidence

    with evidence._BUNDLES_LOCK:
        evidence._BUNDLES.clear()
    yield
    with evidence._BUNDLES_LOCK:
        evidence._BUNDLES.clear()


@pytest.fixture
def evidence_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    out = tmp_path / "evidence"
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(out))
    return out


@pytest.fixture
def client(tmp_path: Path, evidence_dir: Path) -> TestClient:
    from novafabric.server import deps

    store = tmp_path / "runs"
    store.mkdir()
    _write_capsule(store, CLEAN_RUN, unsafe_skips=[])
    _write_capsule(
        store, SKIPPED_RUN, unsafe_skips=[{"path": "outputs/blob.bin", "reason": "binary"}]
    )
    cfg = ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    app = create_app(cfg)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    return TestClient(app, raise_server_exceptions=False)


def _bundles(evidence_dir: Path) -> list[Path]:
    return sorted(evidence_dir.glob("*.zip")) if evidence_dir.exists() else []


def _register_agent(client: TestClient) -> str:
    resp = client.post("/v0/assets", json={"spec_yaml": AGENT_YAML})
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


class TestPromoteForceFlag:
    @pytest.mark.parametrize("value", NOT_BOOLEANS)
    def test_a_non_boolean_force_is_400_and_promotes_nothing(
        self, client: TestClient, value: Any
    ) -> None:
        asset_id = _register_agent(client)
        resp = client.put(
            f"/v0/assets/{asset_id}/promote", json={"to_status": "staging", "force": value}
        )
        assert resp.status_code == 400, resp.text
        assert resp.json()["error"]["code"] == "bad_request"
        assert "force" in resp.json()["error"]["message"]
        after = client.get(f"/v0/assets/{asset_id}").json()
        assert after["status"] == "development"
        assert after["forced_promotion"] is False

    def test_force_false_still_runs_the_eval_gate(self, client: TestClient) -> None:
        asset_id = _register_agent(client)
        resp = client.put(
            f"/v0/assets/{asset_id}/promote", json={"to_status": "staging", "force": False}
        )
        assert resp.status_code == 412, resp.text

    @pytest.mark.parametrize("body_extra", [{}, {"force": None}])
    def test_absent_or_null_force_is_not_forced(
        self, client: TestClient, body_extra: dict[str, Any]
    ) -> None:
        asset_id = _register_agent(client)
        resp = client.put(
            f"/v0/assets/{asset_id}/promote", json={"to_status": "staging", **body_extra}
        )
        assert resp.status_code == 412, resp.text

    def test_force_true_still_overrides_the_eval_gate(self, client: TestClient) -> None:
        asset_id = _register_agent(client)
        resp = client.put(
            f"/v0/assets/{asset_id}/promote", json={"to_status": "staging", "force": True}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "staging"
        assert resp.json()["forced_promotion"] is True


class TestEvidenceAllowUnsafeSkipsFlag:
    @pytest.mark.parametrize("value", NOT_BOOLEANS)
    def test_a_non_boolean_waiver_is_400_and_writes_no_bundle(
        self, client: TestClient, evidence_dir: Path, value: Any
    ) -> None:
        resp = client.post(
            "/v0/evidence", json={"run_id": SKIPPED_RUN, "allow_unsafe_skips": value}
        )
        assert resp.status_code == 400, resp.text
        assert "allow_unsafe_skips" in resp.json()["error"]["message"]
        assert _bundles(evidence_dir) == []

    @pytest.mark.parametrize("body_extra", [{}, {"allow_unsafe_skips": None},
                                            {"allow_unsafe_skips": False}])
    def test_without_a_true_waiver_unsafe_skips_still_refuse(
        self, client: TestClient, evidence_dir: Path, body_extra: dict[str, Any]
    ) -> None:
        resp = client.post("/v0/evidence", json={"run_id": SKIPPED_RUN, **body_extra})
        assert resp.status_code == 409, resp.text
        assert "unsafe_skips" in resp.json()["error"]["message"]
        assert _bundles(evidence_dir) == []

    def test_a_clean_capsule_exports_with_a_boolean_flag(
        self, client: TestClient, evidence_dir: Path
    ) -> None:
        resp = client.post(
            "/v0/evidence", json={"run_id": CLEAN_RUN, "allow_unsafe_skips": False}
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["run_id"] == CLEAN_RUN
        assert [p.name for p in _bundles(evidence_dir)] == [f"{CLEAN_RUN}.zip"]
