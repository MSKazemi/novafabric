"""A server replay never evaluates a capsule's own tool schema; the CLI engine does.

The capsule supplies the schema and evaluating it has no time limit, so in a server
process it could hold the interpreter. The tests use a schema that is merely violated,
never a slow one: a regression fails here instead of hanging.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from novafabric.capture import schema_validation
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags
from novafabric.serve.app import create_app
from novafabric.server.routes import replays

RUN_ID = "01KSERVERSCHEMACHECK000001"
TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _capsule(base: Path) -> Path:
    capsule = base / RUN_ID
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"schema_version": "0.1.0", "run_id": RUN_ID})
    )
    (capsule / "args.json").write_text(json.dumps({"type": "string"}))
    (capsule / "tool-calls.jsonl").write_text(json.dumps({
        "tool_call_id": "t1", "tool_name": "search", "arguments": 1,
        "arguments_schema_ref": "args.json",
    }) + "\n")
    return capsule


def _forbid_evaluation(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def spy(*args: object, **kwargs: object) -> None:
        calls.append("evaluated")

    monkeypatch.setattr(schema_validation, "compute_verdict", spy)
    return calls


@pytest.mark.parametrize("route", ["forensic", "dry-run", "semantic", "exact"])
def test_serve_replay_does_not_evaluate_the_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    _capsule(tmp_path / "runs")
    client = TestClient(create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=None, static_dir=None
    ))
    calls = _forbid_evaluation(monkeypatch)

    resp = client.post(
        f"/api/runs/{RUN_ID}/replay/{route}", headers=HEADERS, json={"confirmed": True}
    )

    assert resp.status_code == 200, resp.text
    assert calls == []
    assert "not_checked" in resp.text
    if route == "exact":
        assert "schema drift was not checked" in resp.text


@pytest.mark.parametrize("mode", ["forensic", "dry_run"])
def test_server_replay_job_does_not_evaluate_the_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    capsule = _capsule(tmp_path / "runs")
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    calls = _forbid_evaluation(monkeypatch)
    store = replays._jobs()
    store.enqueue("replay", {}, max_attempts=1, job_id=mode)
    store.claim_job(mode, "w", lease_seconds=60)

    replays._run_replay_job(mode, "w", capsule, mode)

    report = (store.get(mode).result or {})["report"]
    assert calls == []
    assert report["schema_drift_check"] == "not_checked"


def test_the_cli_engine_still_checks(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "runs")

    result = ReplayEngine(
        capsule_dir=capsule, flags=ReplayFlags(mode="forensic"), base_dir=tmp_path / "out"
    ).run()

    assert result.schema_drift is not None
    assert result.schema_drift_check is None
