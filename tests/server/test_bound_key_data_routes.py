"""A workspace-bound key cannot read or change stored data (ADR-0294 D2, enforcement on).

Capsules, assets, lineage, evidence, seals and replays record no workspace, so a
bound key cannot be shown its own part of them: it is refused instead. It may
still upload a new capsule.
"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import yaml  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import api_keys, key_binding, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ApiKeysConfig, ReplaysConfig, ServerConfig  # noqa: E402

REFUSED = "workspace_binding_org_scope"

_SPEC = """\
novafabric_spec_version: "0.1"
asset_type: model
name: their-model
version: "1.0.0"
status: development
spec:
  framework: pytorch
  artifact_path: /tmp/model.pt
"""
_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
_SCORE = {
    "name": "answer_correct",
    "value": True,
    "value_type": "boolean",
    "source": "judge",
    "evaluator_id": "ci://acme/repo#judge@v3",
    "subject": _SPAN,
    "eval_card_digest": "sha256:" + "6" * 64,
}


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    key_binding._audit_window.clear()  # noqa: SLF001 — isolate the window per test


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "registry.db"
    org = workspace_store.create_org("acme", "Acme", "t", db_path=path)
    for slug in ("ml", "other"):
        workspace_store.create_workspace(org["id"], slug, slug, "t", db_path=path)
    return path


def _redaction_proof(run_id: str) -> dict[str, Any]:
    from novafabric.capture.secrets import recompute_chain_hash

    severities = ("critical", "high", "medium", "low", "info")
    return recompute_chain_hash(
        {
            "schema_version": "0.1.0",
            "proof_id": "01PROOF0000000000000000001",
            "capsule_run_id": run_id,
            "created_at": "2026-08-06T10:00:00+00:00",
            "scanner": {"name": "novafabric.secrets", "version": "0.2.0",
                        "engine": "regex", "engine_version": "0.2.0"},
            "packs": [],
            "targets": [],
            "findings_count": {"total": 0, "by_severity": dict.fromkeys(severities, 0)},
            "findings": [],
            "bytes_scanned": 0,
            "bytes_redacted": 0,
            "unsafe_skips": [],
        }
    )


@pytest.fixture
def theirs(tmp_path: Path) -> Path:
    """A capsule the bound key did not write, complete enough to score and export."""
    cdir = tmp_path / "capsules" / "r-other"
    cdir.mkdir(parents=True)
    manifest = {
        "schema_version": "0.1.0",
        "novafabric_version": "0.6.12",
        "run_id": "r-other",
        "created_at": "2026-08-06T10:00:00+00:00",
        "finished_at": "2026-08-06T10:00:01+00:00",
        "duration_ms": 1000,
        "command": ["their-command"],
        "exit_code": 0,
        "status": "success",
        "capture_mode": "cli-wrapper",
        "model_call_count": 0,
        "tool_call_count": 0,
        "mutating_tool_count": 0,
    }
    (cdir / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (cdir / "trace.jsonl").write_text(
        json.dumps({"span_id": "root", "span_digest": _SPAN}) + "\n", encoding="utf-8"
    )
    for name in ("model-calls.jsonl", "tool-calls.jsonl", "assets.jsonl"):
        (cdir / name).write_text("", encoding="utf-8")
    (cdir / "env.lock").write_text("{}", encoding="utf-8")
    (cdir / "redaction-proof.json").write_text(
        json.dumps(_redaction_proof("r-other")), encoding="utf-8"
    )
    (cdir / "inputs").mkdir()
    (cdir / "outputs").mkdir()
    return cdir


def _client(db: Path, *, enforce: bool = True) -> TestClient:
    cfg = ServerConfig(
        db_path=str(db),
        api_keys=ApiKeysConfig(enforce_workspace_binding=enforce),
        replays=ReplaysConfig(allow_mocked=True),
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _auth(db: Path, workspace: str | None) -> dict[str, str]:
    key, _ = api_keys.create_key("svc", ["admin"], actor="t", workspace=workspace, db_path=db)
    return {"Authorization": f"Bearer {key}"}


def _refused(response: Any) -> None:
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == REFUSED


@pytest.mark.parametrize(
    "path",
    [
        "/v0/capsules",
        "/v0/capsules/r-other",
        "/v0/lineage/nodes",
        "/v0/lineage/blast-radius?ref=r-other",
        "/v0/lineage/provenance?ref=r-other",
        "/v0/lineage/replay-chain?run_id=r-other",
        "/v0/runs/suggest-register",
        "/v0/assets",
        "/v0/seal/policy",
        "/v0/seal/r-other/proposals",
        "/metrics",
    ],
)
def test_a_bound_key_reads_no_stored_data(db: Path, theirs: Path, path: str) -> None:
    response = _client(db).get(path, headers=_auth(db, "ml"))

    _refused(response)
    assert "their-command" not in response.text


def test_a_bound_key_cannot_score_another_capsule(db: Path, theirs: Path) -> None:
    before = sorted(p.name for p in theirs.iterdir())

    _refused(
        _client(db).post(
            "/v0/capsules/r-other/scores", headers=_auth(db, "ml"), json=_SCORE
        )
    )

    assert sorted(p.name for p in theirs.iterdir()) == before


def test_a_bound_key_cannot_export_another_capsule(
    tmp_path: Path, db: Path, theirs: Path
) -> None:
    _refused(
        _client(db).post("/v0/evidence", headers=_auth(db, "ml"), json={"run_id": "r-other"})
    )

    assert list(tmp_path.rglob("r-other.zip")) == []


def test_a_bound_key_cannot_register_an_asset(db: Path) -> None:
    client = _client(db)

    _refused(
        client.post("/v0/assets", headers=_auth(db, "ml"), json={"spec_yaml": _SPEC})
    )

    assert client.get("/v0/assets", headers=_auth(db, None)).json()["items"] == []


def test_a_bound_key_cannot_schedule_a_replay(db: Path, theirs: Path) -> None:
    _refused(
        _client(db).post(
            "/v0/replays",
            headers=_auth(db, "ml"),
            json={"run_id": "r-other", "mode": "forensic"},
        )
    )


def test_the_same_writes_succeed_for_an_unbound_key(db: Path, theirs: Path) -> None:
    """The control for the three refusals above: the requests themselves are good."""
    client = _client(db)
    headers = _auth(db, None)

    score = client.post("/v0/capsules/r-other/scores", headers=headers, json=_SCORE)
    bundle = client.post("/v0/evidence", headers=headers, json={"run_id": "r-other"})
    asset = client.post("/v0/assets", headers=headers, json={"spec_yaml": _SPEC})

    assert (score.status_code, bundle.status_code, asset.status_code) == (201, 202, 201), (
        score.text, bundle.text, asset.text,
    )


def test_a_bound_key_can_still_upload_a_capsule(tmp_path: Path, db: Path) -> None:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("capsule.yaml", "run_id: r-mine\nstatus: completed\n")

    response = _client(db).post(
        "/v0/capsules",
        headers=_auth(db, "ml"),
        files={"capsule": ("r-mine.zip", archive.getvalue(), "application/zip")},
    )

    assert response.status_code == 201, response.text
    assert (tmp_path / "capsules" / "r-mine" / "capsule.yaml").is_file()


@pytest.mark.parametrize(("enforce", "workspace"), [(True, None), (False, "ml")])
def test_unbound_keys_and_enforcement_off_still_read_capsules(
    db: Path, theirs: Path, enforce: bool, workspace: str | None
) -> None:
    client = _client(db, enforce=enforce)

    response = client.get("/v0/capsules/r-other", headers=_auth(db, workspace))

    assert response.status_code == 200, response.text
