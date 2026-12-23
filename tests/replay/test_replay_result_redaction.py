"""Secret redaction of what a replay writes: check details, drift messages, the rest of
the result file, scan-secrets."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.file_effects import OBSERVED_OPERATIONS
from novafabric.cli.main import app
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags
from novafabric.replay._result import ReplayResult, write_replay_result

_runner = CliRunner()


@pytest.fixture
def full_content(monkeypatch: pytest.MonkeyPatch) -> None:
    """Secret redaction of values a result *states*: a level that keeps them.
    Below it they are digests (``test_replay_result_content.py``)."""
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")

# Built at run time, so no file in this repository holds a token-shaped string.
_TOKEN = "gh" + "p_" + "a1B2c3D4e5F6" * 3
#: A rule finds this one only beside the name of its key.
_NAMED_KEY = "aws_secret_access_key"
_NAMED = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


def _capsule(tmp_path: Path, model_calls: list[Any], tool_calls: list[Any]) -> Path:
    capsule = tmp_path / "run-redact"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.dump({
        "schema_version": "0.1.0", "run_id": "run-redact", "status": "success",
        "command": [], "capture_mode": "cli-wrapper",
    }))
    for name, records in (("model-calls", model_calls), ("tool-calls", tool_calls)):
        (capsule / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return capsule


def _replay(tmp_path: Path, capsule: Path, **flags: Any) -> tuple[Any, Path]:
    base = tmp_path / "replays"
    result = ReplayEngine(capsule_dir=capsule, flags=ReplayFlags(**flags), base_dir=base).run()
    return result, base / result.replay_id


def _written(result_dir: Path, name: str) -> dict[str, Any]:
    return yaml.safe_load((result_dir / name).read_text())


# ── intervention check details ───────────────────────────────────────────────


def _intervene(tmp_path: Path, checks: list[dict[str, Any]]) -> tuple[Any, Path]:
    message = {"role": "assistant", "content": f"answer {_TOKEN}"}
    capsule = _capsule(
        tmp_path,
        [{
            "model_call_id": "m1",
            "gen_ai.request.messages": [{"role": "user", "content": f"use {_TOKEN}"}],
            "gen_ai.response.choices": [{"index": 0, "message": message}],
        }],
        [{"tool_call_id": "t1", "tool_name": "login",
          "arguments": {_NAMED_KEY: _NAMED, "note": _TOKEN},
          "result": {_NAMED_KEY: _NAMED}}],
    )
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.dump({
        "target": {"stream": "tool-calls", "event_index": 0},
        "mutate_payload": {"tool_name": "login"},
        "checks": [{"event_index": 0, **check} for check in checks],
    }))
    return _replay(tmp_path, capsule, mode="intervention", intervention_file=spec)


@pytest.mark.parametrize("check", [
    {"field": "gen_ai.request.messages", "equals": "x"},
    {"field": "gen_ai.response.choices.0.message.content", "equals": "x"},
    {"field": "gen_ai.response.choices.0.message.content", "contains": "x"},
    {"stream": "tool-calls", "field": "arguments", "equals": "x"},
    {"stream": "tool-calls", "field": f"arguments.{_NAMED_KEY}", "equals": "x"},
    {"stream": "tool-calls", "field": "result", "equals": "x"},
    {"field": "model_call_id", "equals": f"expected {_TOKEN}"},
    {"field": "model_call_id", "contains": _TOKEN},
    {"stream": "tool-calls", "field": f"result.{_NAMED_KEY}", "equals": _NAMED},
], ids=[
    "prompt", "response", "response-contains", "arguments", "argument-by-name", "result",
    "spec-equals", "spec-contains", "spec-by-name",
])
@pytest.mark.usefixtures("full_content")
def test_a_check_detail_holds_no_secret_in_either_file(
    tmp_path: Path, check: dict[str, Any]
) -> None:
    _result, result_dir = _intervene(tmp_path, [{"name": "c", **check}])

    for name in ("replay_result.yaml", "capsule.yaml"):
        document = _written(result_dir, name)
        (outcome,) = document["intervention"]["checks"]
        assert _TOKEN not in outcome["detail"], (name, outcome["detail"])
        assert _NAMED not in outcome["detail"], (name, outcome["detail"])
        assert "[REDACTED:" in outcome["detail"]


@pytest.mark.usefixtures("full_content")
def test_redaction_does_not_change_whether_a_check_passes(tmp_path: Path) -> None:
    result, _ = _intervene(tmp_path, [
        {"name": "same", "stream": "tool-calls", "field": f"result.{_NAMED_KEY}",
         "equals": _NAMED},
        {"name": "other", "stream": "tool-calls", "field": f"result.{_NAMED_KEY}",
         "equals": "[REDACTED:aws-secret-access-key]"},
        {"name": "part", "field": "gen_ai.response.choices.0.message.content",
         "contains": _TOKEN},
    ])

    assert [c["passed"] for c in result.intervention["checks"]] == [True, False, True]


@pytest.mark.usefixtures("full_content")
def test_a_detail_without_a_secret_is_unchanged(tmp_path: Path) -> None:
    result, _ = _intervene(
        tmp_path, [{"name": "c", "field": "model_call_id", "equals": "m2"}]
    )

    assert result.intervention["checks"][0]["detail"] == "model_call_id == 'm2': got 'm1'"


# ── replay schema drift ──────────────────────────────────────────────────────


@pytest.mark.parametrize(("arguments", "schema", "secret"), [
    ({"note": _TOKEN}, {"properties": {"note": {"type": "integer"}}}, _TOKEN),
    ({"note": f"a\n{_TOKEN}"}, {"properties": {"note": {"maxLength": 1}}}, _TOKEN),
    ({_NAMED_KEY: _NAMED}, {"properties": {_NAMED_KEY: {"type": "integer"}}}, _NAMED),
    ({_NAMED_KEY: _NAMED}, {"type": "array"}, _NAMED),
    ([{_NAMED_KEY: _NAMED}], {"type": "object"}, _NAMED),
], ids=["leaf", "after-newline", "leaf-by-name", "whole-object", "list"])
@pytest.mark.usefixtures("full_content")
def test_a_drift_message_holds_no_secret(
    tmp_path: Path, arguments: Any, schema: dict[str, Any], secret: str
) -> None:
    capsule = _capsule(tmp_path, [], [{
        "tool_call_id": "t1", "tool_name": "login", "status": "success",
        "arguments": arguments, "arguments_schema_ref": "schema.json",
    }])
    (capsule / "schema.json").write_text(json.dumps(schema))

    _result, result_dir = _replay(tmp_path, capsule, mode="forensic")

    (finding,) = _written(result_dir, "replay_result.yaml")["schema_drift"]
    assert finding["arguments_valid"] is False
    messages = " ".join(e["message"] for e in finding["errors"])
    assert secret not in messages, messages
    assert "[REDACTED:" in messages


def test_the_verdict_capture_stores_is_unchanged(tmp_path: Path) -> None:
    """Redacting a key-named value is a replay-time step only."""
    from novafabric.capture.schema_validation import compute_verdict

    (tmp_path / "schema.json").write_text(json.dumps({"type": "integer"}))
    record = {"arguments": "plain words", "arguments_schema_ref": "schema.json"}

    verdict = compute_verdict(record, tmp_path)

    assert verdict is not None
    assert verdict["errors"][0]["message"] == "'plain words' is not of type 'integer'"


# ── scan-secrets reads replay_result.yaml ────────────────────────────────────


def _result_dir(tmp_path: Path, detail: str, *, proof: bool) -> Path:
    directory = tmp_path / "result"
    directory.mkdir()
    # Long enough that yaml.dump folds the line.
    (directory / "replay_result.yaml").write_text(yaml.dump({
        "replay_id": "r1",
        "intervention": {"checks": [{"name": "c", "passed": False, "detail": detail}]},
    }))
    if proof:
        (directory / "redaction-proof.json").write_text(json.dumps(
            {"findings": [], "findings_count": {"total": 0}}
        ))
    return directory


@pytest.mark.parametrize("proof", [True, False], ids=["with-proof", "without-proof"])
def test_scan_secrets_reports_a_secret_in_the_replay_result(
    tmp_path: Path, proof: bool
) -> None:
    directory = _result_dir(tmp_path, "got " + "words " * 30 + _TOKEN, proof=proof)

    plain = _runner.invoke(app, ["scan-secrets", str(directory)])
    gated = _runner.invoke(app, ["scan-secrets", str(directory), "--fail-on", "high"])

    assert "github-token" in plain.output
    assert "replay_result.yaml" in plain.output
    assert _TOKEN not in plain.output + gated.output
    assert plain.exit_code == (0 if proof else 1), plain.output
    assert gated.exit_code == 2, gated.output


def test_scan_secrets_finds_a_name_anchored_secret_in_the_replay_result(tmp_path: Path) -> None:
    directory = _result_dir(tmp_path, "unused", proof=True)
    (directory / "replay_result.yaml").write_text(yaml.dump({"error": {_NAMED_KEY: _NAMED}}))

    result = _runner.invoke(app, ["scan-secrets", str(directory), "--fail-on", "high"])

    assert result.exit_code == 2, result.output
    assert "aws-secret-access-key" in result.output


def test_scan_secrets_json_lists_the_replay_result_findings(tmp_path: Path) -> None:
    directory = _result_dir(tmp_path, f"got {_TOKEN}", proof=True)

    result = _runner.invoke(app, ["scan-secrets", str(directory), "--json"])

    shown = json.loads(result.stdout)
    assert [f["rule_id"] for f in shown["replay_result"]["findings"]] == ["github-token"]
    assert _TOKEN not in result.output


def test_scan_secrets_is_quiet_about_a_clean_replay_result(tmp_path: Path) -> None:
    directory = _result_dir(tmp_path, "got 'm1'", proof=True)

    result = _runner.invoke(app, ["scan-secrets", str(directory), "--fail-on", "low"])

    assert result.exit_code == 0, result.output
    assert "no findings" in result.output
    assert "replay_result" not in json.loads(
        _runner.invoke(app, ["scan-secrets", str(directory), "--json"]).stdout
    )


def test_scan_secrets_does_not_pass_a_replay_result_it_cannot_read(tmp_path: Path) -> None:
    directory = _result_dir(tmp_path, "unused", proof=True)
    (directory / "replay_result.yaml").unlink()
    (directory / "replay_result.yaml").symlink_to(tmp_path / "elsewhere.yaml")
    (tmp_path / "elsewhere.yaml").write_text("a: 1\n")

    result = _runner.invoke(app, ["scan-secrets", str(directory), "--fail-on", "low"])

    assert result.exit_code == 1, result.output
    assert "not scanned replay_result.yaml" in " ".join(result.output.split())


def test_the_dashboard_scan_reads_the_replay_result_too(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    run_id = "01HXAY7M5JZ8R7K4P9DPBYK2AA"
    runs = tmp_path / "runs"
    directory = runs / run_id
    directory.mkdir(parents=True)
    (directory / "capsule.yaml").write_text(yaml.dump({"run_id": run_id, "status": "success"}))
    (directory / "redaction-proof.json").write_text(json.dumps(
        {"findings": [], "findings_count": {"total": 0, "by_severity": {}}}
    ))
    (directory / "replay_result.yaml").write_text(yaml.dump({"error": {"message": _TOKEN}}))
    token = "test-token-1234567890abcdef"
    client = TestClient(create_app(capsule_dir=runs, token=token))

    response = client.get(
        f"/api/runs/{run_id}/scan-secrets?fail_on=high",
        headers={"host": "127.0.0.1:4321", "authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.text
    assert "github-token" in response.text and _TOKEN not in response.text
    assert response.json()["findings_count"]["total"] == 1
    assert response.json()["triggered"] is True


def test_a_replay_result_refused_by_the_yaml_limits_is_not_counted_as_fully_scanned(
    tmp_path: Path,
) -> None:
    from novafabric.capture.seal_scan import scan_replay_result

    (tmp_path / "replay_result.yaml").write_text("a: " + "[" * 500 + "]" * 500 + "\n")

    findings, incomplete = scan_replay_result(tmp_path)

    assert findings == []
    assert incomplete is True


# ── every other string of replay_result.yaml ─────────────────────────────────


def test_the_result_file_masks_a_secret_in_any_field(tmp_path: Path) -> None:
    shown = f"report-{_TOKEN}.txt"
    result = ReplayResult(
        replay_id="r", replay_of_run_id="o", mode="mocked", status="failure",
        start_time="s", end_time="e", duration_ms=1, policy_flags_used=[],
        env_warnings=[{"kind": "k", "message": shown}],
        divergence_reason=shown,
        error={"type": "ReplayLaunchError", "message": shown},
        replay_contract={"tool_calls_live_by_tool": [{"tool_name": shown, "count": 1}]},
        fidelity={"checks": [{
            "name": "file_writes_not_recorded", "note": shown, "recorded": [_NAMED_KEY, _NAMED],
            "differences": [{"path": shown, _NAMED_KEY: _NAMED}],
        }]},
    )

    text = write_replay_result(result, tmp_path).read_text()

    assert _TOKEN not in text and _NAMED not in text
    assert "report-[REDACTED:github-token].txt" in text
    assert result.divergence_reason == shown  # the caller's object is not rewritten


def test_the_result_file_keeps_its_digests_ids_and_names(tmp_path: Path) -> None:
    hex64 = hashlib.sha256(b"x").hexdigest()
    checks = [{
        "name": "stdout_sha256", "recorded": f"sha256:{hex64}", "replayed": hex64,
        "note": f"digest {hex64}, commit {hex64[:40]}, id {hex64[:32]}",
        "differences": [{"path": f"out/{hex64}.bin"}],
    }]
    result = ReplayResult(
        replay_id="01JZZZZZZZZZZZZZZZZZZZZZZZ", replay_of_run_id=hex64[:32], mode="mocked",
        status="success", start_time="s", end_time="e", duration_ms=1,
        policy_flags_used=[], env_warnings=[], fidelity={"checks": checks},
    )

    written = yaml.safe_load(write_replay_result(result, tmp_path).read_text())

    assert written == result.as_dict()


@pytest.mark.usefixtures("full_content")
def test_a_file_name_the_replay_writes_is_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "work.py"  # the name is put together at run time
    script.write_text(
        "open('report-' + 'gh' + 'p_' + 'a1B2c3D4e5F6' * 3 + '.txt', 'w').write('x')\n"
    )
    capsule = tmp_path / "run-files"
    capsule.mkdir()
    effects = json.dumps({
        "schema": "novafabric.file-effects/1", "observer": "python-open-audit-hook",
        "complete": True, "files": [], "operations": list(OBSERVED_OPERATIONS),
    }).encode()
    (capsule / "file-effects.json").write_bytes(effects)
    (capsule / "capsule.yaml").write_text(yaml.dump({
        "run_id": "run-files", "capture_mode": "cli-wrapper", "exit_code": 0,
        "command": [sys.executable, str(script)],
        "evidence_digests": {"file-effects.json": {
            "sha256": "sha256:" + hashlib.sha256(effects).hexdigest(),
            "size_bytes": len(effects),
        }},
    }))
    for name in ("model-calls.jsonl", "tool-calls.jsonl"):
        (capsule / name).write_text("")
    monkeypatch.chdir(tmp_path)

    _result, result_dir = _replay(tmp_path, capsule, mode="mocked")

    text = (result_dir / "replay_result.yaml").read_text()
    assert "report-[REDACTED:github-token].txt" in text
    assert _TOKEN not in text
