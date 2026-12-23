"""A server replay never matches a capsule's own regex; the CLI engine does.

The capsule supplies the expression and matching it has no time limit, so in a server
process it could hold the interpreter. Other schemas are checked as usual. The tests
use harmless expressions: a regression fails here instead of hanging.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from novafabric import _jsonschema_offline
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags
from novafabric.serve.app import create_app
from novafabric.server.routes import replays

RUN_ID = "01KSERVERSCHEMACHECK000001"
TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


#: Violated by the recorded argument (the integer 1).
PLAIN = {"type": "string"}
NESTED_PATTERN = {
    "$defs": {"name": {"anyOf": [{"type": "string", "pattern": "^a$"}]}},
    "$ref": "#/$defs/name",
}
PATTERN_PROPERTIES = {"allOf": [{"patternProperties": {"^a$": {}}}], "type": "string"}


def _capsule(base: Path, schema: dict[str, object] = NESTED_PATTERN) -> Path:
    capsule = base / RUN_ID
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"schema_version": "0.1.0", "run_id": RUN_ID})
    )
    (capsule / "args.json").write_text(json.dumps(schema))
    (capsule / "tool-calls.jsonl").write_text(json.dumps({
        "tool_call_id": "t1", "tool_name": "search", "arguments": 1,
        "arguments_schema_ref": "args.json",
    }) + "\n")
    return capsule


def _spy_on_validators(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    built: list[object] = []
    real = _jsonschema_offline.offline_validator

    def spy(schema: object, **kwargs: Any) -> Any:
        built.append(schema)
        return real(schema, **kwargs)

    monkeypatch.setattr(_jsonschema_offline, "offline_validator", spy)
    return built


@pytest.mark.parametrize("route", ["forensic", "dry-run", "semantic", "exact"])
def test_serve_replay_does_not_evaluate_the_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    _capsule(tmp_path / "runs")
    client = TestClient(create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=None, static_dir=None
    ))
    built = _spy_on_validators(monkeypatch)

    resp = client.post(
        f"/api/runs/{RUN_ID}/replay/{route}", headers=HEADERS, json={"confirmed": True}
    )

    assert resp.status_code == 200, resp.text
    assert built == []
    assert "not_checked" in resp.text
    if route == "exact":
        assert "schema drift was not checked" in resp.text


@pytest.mark.parametrize("mode", ["forensic", "dry_run"])
def test_server_replay_job_does_not_evaluate_the_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    capsule = _capsule(tmp_path / "runs")
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    built = _spy_on_validators(monkeypatch)
    store = replays._jobs()
    store.enqueue("replay", {}, max_attempts=1, job_id=mode)
    store.claim_job(mode, "w", lease_seconds=60)

    replays._run_replay_job(mode, "w", capsule, mode)

    report = (store.get(mode).result or {})["report"]
    assert built == []
    assert report["schema_drift_check"] == "not_checked"


@pytest.mark.parametrize("schema", [NESTED_PATTERN, PATTERN_PROPERTIES])
def test_the_cli_engine_still_checks_regex_schemas(
    tmp_path: Path, schema: dict[str, object]
) -> None:
    capsule = _capsule(tmp_path / "runs", schema)

    result = ReplayEngine(
        capsule_dir=capsule, flags=ReplayFlags(mode="forensic"), base_dir=tmp_path / "out"
    ).run()

    assert result.schema_drift is not None
    assert result.schema_drift_check is None


def test_a_server_replay_still_checks_other_schemas(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "runs", PLAIN)

    result = ReplayEngine(
        capsule_dir=capsule, flags=ReplayFlags(mode="exact"), base_dir=tmp_path / "out",
        evaluate_regex_schemas=False,
    ).run()

    assert result.schema_drift is not None
    assert result.schema_drift_check is None
    assert "schema drift blocks exact replay" in str(result.exact_reasons)
    assert "was not checked" not in str(result.exact_reasons)
