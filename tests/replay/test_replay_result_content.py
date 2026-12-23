"""What a replay result keeps of model and tool content.

By default ``replay_result.yaml`` (and the copy of the intervention checks in the
intervention capsule) holds keyed digests instead of intervention check values,
schema error messages and the file names of the fidelity checks. The values are
kept only at a capture level that already stores payloads. Without a usable key
neither the value nor a digest is written.

The canaries are ordinary text on purpose: no secret rule would mask them.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.content_digest import digest_key_path
from novafabric.cli.main import app
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags

_runner = CliRunner()

_PROMPT = "canary prompt about patient Zed"
_RESPONSE = "canary response diagnosis"
_ARGUMENT = "canary argument value"
_RESULT = "canary tool result value"
_EXPECTED = "canary expected value"
_SUBSTITUTE = "canary substituted answer"
_CANARIES = (_PROMPT, _RESPONSE, _ARGUMENT, _RESULT, _EXPECTED, _SUBSTITUTE)


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's shell may export a level; the default is what is under test."""
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    for var in ("FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(var, raising=False)


def _break_the_key() -> None:
    path = digest_key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"short")
    path.chmod(0o600)


def _capsule(tmp_path: Path, model_calls: list[Any], tool_calls: list[Any]) -> Path:
    capsule = tmp_path / "run-content"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({
        "schema_version": "0.1.0", "run_id": "run-content", "status": "success",
        "command": [], "capture_mode": "cli-wrapper",
    }))
    for name, records in (("model-calls", model_calls), ("tool-calls", tool_calls)):
        (capsule / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return capsule


def _replay(tmp_path: Path, capsule: Path, **flags: Any) -> tuple[Any, Path]:
    base = tmp_path / "replays"
    result = ReplayEngine(capsule_dir=capsule, flags=ReplayFlags(**flags), base_dir=base).run()
    return result, base / result.replay_id


# ── intervention checks ──────────────────────────────────────────────────────

_CHECKS: list[dict[str, Any]] = [
    {"name": "prompt", "field": "gen_ai.request.messages.0.content", "equals": _EXPECTED},
    {"name": "response", "field": "gen_ai.response.choices.0.message.content",
     "equals": _SUBSTITUTE},
    {"name": "arguments", "stream": "tool-calls", "field": "arguments.q", "equals": _ARGUMENT},
    {"name": "result", "stream": "tool-calls", "field": "result", "contains": _EXPECTED},
]


def _intervention_capsule(tmp_path: Path) -> tuple[Path, Path]:
    capsule = _capsule(
        tmp_path,
        [{
            "model_call_id": "m1",
            "gen_ai.request.messages": [{"role": "user", "content": _PROMPT}],
            "gen_ai.response.choices": [
                {"index": 0, "message": {"role": "assistant", "content": _RESPONSE}}
            ],
        }],
        [{"tool_call_id": "t1", "tool_name": "lookup",
          "arguments": {"q": _ARGUMENT}, "result": _RESULT}],
    )
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.safe_dump({
        "target": {"stream": "model-calls", "event_index": 0},
        "replace_model_response": _SUBSTITUTE,
        "checks": [{"event_index": 0, **check} for check in _CHECKS],
    }))
    return capsule, spec


def _intervene(tmp_path: Path) -> tuple[Any, Path]:
    capsule, spec = _intervention_capsule(tmp_path)
    return _replay(tmp_path, capsule, mode="intervention", intervention_file=spec)


def _both_copies(result_dir: Path) -> list[tuple[str, list[dict[str, Any]], str]]:
    out = []
    for name in ("replay_result.yaml", "capsule.yaml"):
        text = (result_dir / name).read_text()
        out.append((name, yaml.safe_load(text)["intervention"]["checks"], text))
    return out


def test_check_values_are_digests_by_default(tmp_path: Path) -> None:
    result, result_dir = _intervene(tmp_path)

    for name, checks, text in _both_copies(result_dir):
        for canary in _CANARIES:
            assert canary not in text, (name, canary)
        by_name = {c["name"]: c for c in checks}
        # The verdict of each check is still the one decided on the real values.
        assert {n: c["passed"] for n, c in by_name.items()} == {
            "prompt": False, "response": True, "arguments": True, "result": False,
        }
        for check in checks:
            assert check["content_withheld"] is True, name
            assert "withheld" in check["detail"]
            for side in ("expected_digest", "actual_digest"):
                block = check[side]
                assert block["alg"] == "hmac-sha256"
                assert len(block["key_id"]) == 16
                assert len(block["digest"]) == 64 and block["digest"].isupper()
        # Same value, same digest; different values, different digests.
        assert (by_name["response"]["expected_digest"]["digest"]
                == by_name["response"]["actual_digest"]["digest"])
        assert (by_name["prompt"]["expected_digest"]["digest"]
                != by_name["prompt"]["actual_digest"]["digest"])
    for outcome in result.intervention["checks"]:  # what the CLI and routes are given
        assert not any(canary in json.dumps(outcome) for canary in _CANARIES)


@pytest.mark.parametrize(("expected", "actual"), [
    ("5", 5), ("null", None), ("true", True), ('{"a": 1}', {"a": 1}),
], ids=["number", "missing", "boolean", "mapping"])
def test_values_of_different_types_never_share_a_digest(
    tmp_path: Path, expected: str, actual: Any
) -> None:
    capsule = _capsule(
        tmp_path, [], [{"tool_call_id": "t1", "tool_name": "lookup", "result": actual}]
    )
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.safe_dump({
        "target": {"stream": "tool-calls", "event_index": 0},
        "mutate_payload": {"tool_name": "lookup"},
        "checks": [{"name": "c", "stream": "tool-calls", "event_index": 0,
                    "field": "result", "equals": expected}],
    }))

    result, _ = _replay(tmp_path, capsule, mode="intervention", intervention_file=spec)

    (check,) = result.intervention["checks"]
    assert check["passed"] is False
    assert check["expected_digest"]["digest"] != check["actual_digest"]["digest"]


@pytest.mark.parametrize("level", ["forensic", "air_gapped"])
def test_check_values_are_kept_at_a_level_that_stores_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)

    _result, result_dir = _intervene(tmp_path)

    for _name, checks, _text in _both_copies(result_dir):
        by_name = {c["name"]: c for c in checks}
        assert _PROMPT in by_name["prompt"]["detail"]
        assert _EXPECTED in by_name["prompt"]["detail"]
        assert set(by_name["prompt"]) == {"name", "passed", "detail"}
    assert not digest_key_path().exists()  # no digest, so no key


def test_an_unusable_key_omits_the_values_and_the_digests(tmp_path: Path) -> None:
    _break_the_key()

    _result, result_dir = _intervene(tmp_path)

    for name, checks, text in _both_copies(result_dir):
        for canary in _CANARIES:
            assert canary not in text, (name, canary)
        for check in checks:
            assert check["content_withheld"] is True
            assert "expected_digest" not in check and "actual_digest" not in check
            assert check["digest_unavailable"] == "content-digest key refused: not 32 bytes"
    assert digest_key_path().read_bytes() == b"short"  # never replaced


def test_the_cli_does_not_print_check_values(tmp_path: Path) -> None:
    capsule, spec = _intervention_capsule(tmp_path)

    run = _runner.invoke(app, [
        "replay", str(capsule), "-o", str(tmp_path / "replays"),
        "--mode", "intervention", "--intervention-file", str(spec),
    ])

    for canary in _CANARIES:
        assert canary not in run.output, canary


# ── schema drift ─────────────────────────────────────────────────────────────


def _drift(tmp_path: Path) -> dict[str, Any]:
    capsule = _capsule(tmp_path, [], [{
        "tool_call_id": "t1", "tool_name": "lookup", "status": "success",
        "arguments": {"q": _ARGUMENT}, "arguments_schema_ref": "schema.json",
    }])
    (capsule / "schema.json").write_text(json.dumps({"properties": {"q": {"type": "integer"}}}))
    _result, result_dir = _replay(tmp_path, capsule, mode="forensic")
    text = (result_dir / "replay_result.yaml").read_text()
    (finding,) = yaml.safe_load(text)["schema_drift"]
    assert finding["arguments_valid"] is False
    finding["_text"] = text
    return finding


def test_a_schema_error_message_is_a_digest_by_default(tmp_path: Path) -> None:
    finding = _drift(tmp_path)

    assert _ARGUMENT not in finding["_text"]
    (error,) = finding["errors"]
    assert error["content_withheld"] is True
    assert "withheld" in error["message"]
    assert (error["path"], error["keyword"]) == ("$.q", "type")
    assert len(error["message_digest"]["digest"]) == 64


def test_a_schema_error_message_is_kept_at_forensic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")

    (error,) = _drift(tmp_path)["errors"]

    assert error["message"] == f"'{_ARGUMENT}' is not of type 'integer'"
    assert "content_withheld" not in error and "message_digest" not in error


def test_a_schema_error_with_an_unusable_key_has_no_digest(tmp_path: Path) -> None:
    _break_the_key()

    finding = _drift(tmp_path)

    assert _ARGUMENT not in finding["_text"]
    (error,) = finding["errors"]
    assert "message_digest" not in error
    assert error["digest_unavailable"] == "content-digest key refused: not 32 bytes"


# ── file names in the fidelity checks ────────────────────────────────────────

_WORKLOAD = """\
import os, tempfile
open('canary-ledger.txt', 'a').write('row\\n')
open('canary-run-%d.txt' % os.getpid(), 'w').write('x')
open('canary-staging.txt', 'w').write('final')
os.replace('canary-staging.txt', 'canary-final.txt')
print('done')
"""


def _mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str | None = None
) -> tuple[Any, str]:
    work, runs, replays = (tmp_path / n for n in ("work", "runs", "replays"))
    for path in (work, runs, replays):
        path.mkdir()
    monkeypatch.chdir(work)
    (work / "agent.py").write_text(_WORKLOAD)
    captured = _runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, "agent.py"]
    )
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    assert captured.exit_code == 0, captured.output
    if level is not None:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    run = _runner.invoke(app, ["replay", str(capsule), "-o", str(replays)])
    (replay_dir,) = list(replays.iterdir())
    return run, (replay_dir / "replay_result.yaml").read_text()


def _checks(text: str) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in yaml.safe_load(text)["fidelity"]["checks"]}


def test_file_names_are_digests_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, text = _mocked(tmp_path, monkeypatch)

    assert "canary" not in text, text
    assert "canary" not in run.output, run.output
    files = _checks(text)["file_effects"]
    assert files["equal"] is False  # withheld is not equal
    assert files["content_withheld"] is True
    (differs,) = files["differences"]
    assert differs["path"] == "(withheld)"
    assert len(differs["path_digest"]["digest"]) == 64
    assert differs["recorded"] != differs["replayed"]
    moved = [e for e in files["excluded"] if e["rule"] == "moved_to_compared_file"]
    assert moved and all(e["path"] == e["to"] == "(withheld)" for e in moved)
    assert all(e["path_digest"]["digest"] and e["to_digest"]["digest"] for e in moved)
    assert "1 file(s) differ" in files["note"] and "withheld" in files["note"]
    # A file the note only counts (not compared) still has its digest.
    (missing,) = files["uncompared"]
    assert missing["reason"].startswith("the replay did not write")
    assert missing["path"] == "(withheld)"
    assert len(missing["path_digest"]["digest"]) == 64
    only_replay = _checks(text)["file_writes_not_recorded"]
    assert only_replay["content_withheld"] is True
    assert [d["path"] for d in only_replay["differences"]] == ["(withheld)"]
    assert "file names withheld" in run.output


def test_file_names_are_kept_at_forensic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, text = _mocked(tmp_path, monkeypatch, "forensic")

    files = _checks(text)["file_effects"]
    assert [d["path"] for d in files["differences"]] == ["canary-ledger.txt"]
    assert "canary-ledger.txt" in files["note"] and "content_withheld" not in files
    assert "uncompared" not in files
    assert "canary-ledger.txt" in run.output


def test_file_names_with_an_unusable_key_have_no_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name != "posix":
        pytest.skip("key file modes are POSIX")
    _break_the_key()

    _run, text = _mocked(tmp_path, monkeypatch)

    assert "canary" not in text, text
    (differs,) = _checks(text)["file_effects"]["differences"]
    assert differs["path"] == "(withheld)"
    assert "path_digest" not in differs
    assert differs["digest_unavailable"] == "content-digest key refused: not 32 bytes"
