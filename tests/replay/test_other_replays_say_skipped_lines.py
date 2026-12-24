"""Exact, forensic, semantic and intervention replays say which record lines they left out.

Each used to log such a line only, so ``exact`` could call a capsule eligible while a
recorded call was missing from what it had checked.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._engine import ReplayEngine, exact_findings
from novafabric.replay._flags import ReplayFlags
from novafabric.replay._result import ReplayResult

runner = CliRunner()
MODELS, TOOLS = "model-calls.jsonl", "tool-calls.jsonl"
CUT_SHORT = '{"tool_call_id": "t-1", "tool_na\n'
WARNING_MODES = ["forensic", "semantic", "intervention"]
SKIPPED = [
    pytest.param(TOOLS, CUT_SHORT, f"1 line of {TOOLS} could not be read", id="tool line"),
    pytest.param(MODELS, CUT_SHORT * 2, f"2 lines of {MODELS} could not be read", id="model lines"),
    pytest.param(TOOLS, "[1]\n", f"1 line of {TOOLS} could not be read", id="tool not an object"),
    pytest.param(MODELS, "[1]\n", f"1 line of {MODELS} could not be read", id="model not an object"),
]


def _model(n: int) -> dict[str, Any]:
    return {
        "model_call_id": f"m-{n}",
        "span_id": f"s-{n}",
        "gen_ai.request.model": "m",
        "gen_ai.request.seed": 7,
        "gen_ai.response.choices": [
            {"index": 0, "message": {"role": "assistant", "content": "same answer"}}
        ],
    }


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Eligible for exact replay, and scored 1.0 by semantic, when every line is read."""
    for var in ("FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(var, raising=False)
    found = tmp_path / "runs" / "run-1"
    found.mkdir(parents=True)
    (found / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "run-1", "command": ["true"]}))
    (found / "env.lock").write_text(yaml.safe_dump({"mode": "deterministic"}))
    (found / MODELS).write_text("".join(json.dumps(_model(n)) + "\n" for n in range(2)))
    (found / TOOLS).write_text(json.dumps({"tool_call_id": "t-0", "tool_name": "db"}) + "\n")
    return found


def _add(capsule: Path, name: str, text: str) -> None:
    with (capsule / name).open("a", encoding="utf-8") as fh:
        fh.write(text)


def _spec(capsule: Path, *, fatal: bool = False) -> Path:
    check = {
        "name": "kept", "stream": "model-calls", "event_index": 0,
        "field": "gen_ai.response.choices.0.message.content",
        "contains": "nowhere" if fatal else "changed", "fatal": fatal,
    }
    path = capsule.parent.parent / "spec.yaml"
    path.write_text(
        yaml.safe_dump({
            "target": {"stream": "model-calls", "event_index": 0},
            "replace_model_response": {"content": "changed"},
            "checks": [check],
        })
    )
    return path


def _engine(capsule: Path, mode: str, *, fatal: bool = False) -> ReplayResult:
    spec = _spec(capsule, fatal=fatal) if mode == "intervention" else None
    flags = ReplayFlags(mode=mode, intervention_file=spec)
    return ReplayEngine(capsule, flags, base_dir=capsule.parent.parent / "replays").run()


def _cli(capsule: Path, mode: str) -> tuple[int, str]:
    args = ["replay", str(capsule), "--mode", mode, "-o", str(capsule.parent.parent / "out")]
    if mode == "intervention":
        args += ["--intervention-file", str(_spec(capsule))]
    result = runner.invoke(app, args)
    return result.exit_code, " ".join(result.output.split())


def _line_warnings(result: ReplayResult) -> dict[str, dict[str, Any]]:
    return {w["field"]: w for w in result.env_warnings if w["field"] in (MODELS, TOOLS)}


@pytest.mark.parametrize("mode", ["exact", *WARNING_MODES])
def test_a_replay_that_read_every_line_reads_as_before(capsule: Path, mode: str) -> None:
    _add(capsule, TOOLS, "\n  \n")  # a blank line is not a record
    result = _engine(capsule, mode)
    assert result.status == "success", result.error
    assert _line_warnings(result) == {}
    if mode == "exact":
        assert (result.exact_eligible, result.exact_reasons) == (True, [])
    if mode == "semantic":
        assert result.similarity_score == 1.0


@pytest.mark.parametrize(("name", "text", "said"), SKIPPED)
def test_exact_is_not_eligible_when_a_line_cannot_be_read(
    capsule: Path, name: str, text: str, said: str
) -> None:
    _add(capsule, name, text)
    result = _engine(capsule, "exact")
    assert (result.exact_eligible, result.status, result.exit_code) == (False, "failure", 1)
    (reason,) = result.exact_reasons or []
    assert said in reason
    assert result.divergence_reason == reason
    code, printed = _cli(capsule, "exact")
    assert code == 1
    assert "not eligible for exact replay" in printed
    assert printed.count(said) >= 1


def test_exact_names_both_streams_and_keeps_its_other_reasons(capsule: Path) -> None:
    _add(capsule, MODELS, CUT_SHORT)
    _add(capsule, TOOLS, CUT_SHORT + "[1]\n")
    (capsule / "env.lock").write_text(yaml.safe_dump({"mode": "best-effort"}))
    reasons = _engine(capsule, "exact").exact_reasons or []
    assert len(reasons) == 2
    assert any("requires mode=deterministic" in r for r in reasons)
    assert any(f"1 line of {MODELS}, 2 lines of {TOOLS} could not be read" in r for r in reasons)


def test_the_shared_rule_has_a_code_for_it() -> None:
    lock = {"mode": "deterministic"}
    assert exact_findings(lock, [], None, None, unreadable={}) == []
    ((code, _message),) = exact_findings(lock, [], None, None, unreadable={TOOLS: 1})
    assert code == "call_lines_not_read"


@pytest.mark.parametrize("mode", WARNING_MODES)
@pytest.mark.parametrize(("name", "text", "said"), SKIPPED)
def test_the_other_modes_warn_and_still_run(
    capsule: Path, mode: str, name: str, text: str, said: str
) -> None:
    _add(capsule, name, text)
    result = _engine(capsule, mode)
    assert result.status == "success", result.error
    warnings = _line_warnings(result)
    assert list(warnings) == [name]
    assert warnings[name]["severity"] == "major"
    assert said in warnings[name]["message"]
    assert "a recorded call may be missing" in warnings[name]["message"]
    on_disk = capsule.parent.parent / "replays" / result.replay_id / "replay_result.yaml"
    assert yaml.safe_load(on_disk.read_text())["env_warnings"] == result.env_warnings
    code, printed = _cli(capsule, mode)
    assert code == 0
    assert said in printed


@pytest.mark.parametrize("mode", WARNING_MODES)
def test_both_streams_are_named(capsule: Path, mode: str) -> None:
    _add(capsule, MODELS, CUT_SHORT)
    _add(capsule, TOOLS, CUT_SHORT + "[1]\n")
    warnings = _line_warnings(_engine(capsule, mode))
    assert f"1 line of {MODELS} could" in warnings[MODELS]["message"]
    assert f"2 lines of {TOOLS} could" in warnings[TOOLS]["message"]


def test_a_similarity_score_is_said_to_cover_only_what_was_read(capsule: Path) -> None:
    _add(capsule, MODELS, CUT_SHORT)
    result = _engine(capsule, "semantic")
    assert result.similarity_score == 1.0
    message = _line_warnings(result)[MODELS]["message"]
    assert "a similarity score covers only the responses that could be read" in message


def test_an_intervention_stopped_by_a_check_says_it_too(capsule: Path) -> None:
    _add(capsule, TOOLS, CUT_SHORT)
    result = _engine(capsule, "intervention", fatal=True)
    assert result.status == "aborted"
    assert list(_line_warnings(result)) == [TOOLS]
