"""``POST /v0/evidence``: a failed export leaves nothing in the bundle registry.

The route records every export in an in-process registry before building it.
On failure it used to mark the entry ``failed`` and keep it — but a failed
export answers with an error and never returns its ``bundle_id``, so no request
could ever read that entry again. Each refused export (unsafe skips, an invalid
capsule, a crash) leaked one entry for the life of the process. Failed entries
are now removed; a successful export is still registered and readable.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.evidence.bundle import PolicyAuditUnavailableError  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

CLEAN_RUN = "01EVFL00000000000000000001"
SKIPPED_RUN = "01EVFL00000000000000000002"
BROKEN_RUN = "01EVFL00000000000000000003"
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


def _registry() -> dict[str, dict[str, Any]]:
    from novafabric.server.routes import evidence

    with evidence._BUNDLES_LOCK:
        return {k: dict(v) for k, v in evidence._BUNDLES.items()}


@pytest.fixture(autouse=True)
def _fresh_bundle_registry() -> Any:
    from novafabric.server.routes import evidence

    with evidence._BUNDLES_LOCK:
        evidence._BUNDLES.clear()
    yield
    with evidence._BUNDLES_LOCK:
        evidence._BUNDLES.clear()


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    from novafabric.server import deps

    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    store = tmp_path / "runs"
    store.mkdir()
    _write_capsule(store, CLEAN_RUN, unsafe_skips=[])
    _write_capsule(
        store, SKIPPED_RUN, unsafe_skips=[{"path": "outputs/blob.bin", "reason": "binary"}]
    )
    broken = _write_capsule(store, BROKEN_RUN, unsafe_skips=[])
    (broken / "env.lock").unlink()  # a required capsule file: the builder refuses (422)
    cfg = ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    app = create_app(cfg)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    return TestClient(app, raise_server_exceptions=False)


class TestFailedExportsAreForgotten:
    def test_repeated_unsafe_skip_refusals_leave_no_entry(self, client: TestClient) -> None:
        for _ in range(5):
            resp = client.post("/v0/evidence", json={"run_id": SKIPPED_RUN})
            assert resp.status_code == 409, resp.text
        assert _registry() == {}

    def test_an_invalid_capsule_leaves_no_entry(self, client: TestClient) -> None:
        resp = client.post("/v0/evidence", json={"run_id": BROKEN_RUN})
        assert resp.status_code == 422, resp.text
        assert _registry() == {}

    def test_an_unrecorded_policy_decision_is_a_503(self, client: TestClient) -> None:
        with patch(
            "novafabric.evidence.bundle.EvidenceBundleBuilder.build",
            side_effect=PolicyAuditUnavailableError("cannot write /srv/nova/audit.jsonl"),
        ):
            resp = client.post("/v0/evidence", json={"run_id": CLEAN_RUN})
        assert resp.status_code == 503, resp.text
        assert resp.json()["error"]["code"] == "audit_unavailable"
        assert "/srv/nova" not in resp.text
        assert _registry() == {}

    def test_a_crashing_build_leaves_no_entry(self, client: TestClient) -> None:
        with patch(
            "novafabric.evidence.bundle.EvidenceBundleBuilder.build",
            side_effect=RuntimeError("disk on fire"),
        ):
            resp = client.post("/v0/evidence", json={"run_id": CLEAN_RUN})
        assert resp.status_code == 500
        assert _registry() == {}


    def test_a_policy_denial_is_a_403_with_fixed_text(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.policy import PolicyDeniedError

        def deny(*_args: Any, **_kwargs: Any) -> None:
            raise PolicyDeniedError("capsule holds /srv/nova/runs/key.pem", "d-1")

        monkeypatch.setattr(
            "novafabric.evidence.bundle.EvidenceBundleBuilder._run_policy_gate", deny
        )

        resp = client.post("/v0/evidence", json={"run_id": CLEAN_RUN})

        assert resp.status_code == 403, resp.text
        assert "policy denied export [policy.denied]" in resp.json()["error"]["message"]
        assert "/srv/" not in resp.text
        assert _registry() == {}


class TestSuccessfulExportsAreKept:
    def test_a_successful_export_is_registered_and_readable(self, client: TestClient) -> None:
        resp = client.post("/v0/evidence", json={"run_id": CLEAN_RUN})
        assert resp.status_code == 202, resp.text
        bundle_id = resp.json()["bundle_id"]
        assert list(_registry()) == [bundle_id]
        got = client.get(f"/v0/evidence/{bundle_id}")
        assert got.status_code == 200, got.text
        assert got.json()["run_id"] == CLEAN_RUN

    def test_a_failure_does_not_evict_an_earlier_success(self, client: TestClient) -> None:
        ok = client.post("/v0/evidence", json={"run_id": CLEAN_RUN})
        assert ok.status_code == 202, ok.text
        refused = client.post("/v0/evidence", json={"run_id": SKIPPED_RUN})
        assert refused.status_code == 409, refused.text
        assert list(_registry()) == [ok.json()["bundle_id"]]
        assert client.get(f"/v0/evidence/{ok.json()['bundle_id']}").status_code == 200
