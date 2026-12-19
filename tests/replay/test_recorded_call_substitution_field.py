# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""A replay verdict says whether any recorded call was substituted (experimental).

A workload that recorded no model call and no tool call has an empty call inventory.
``replayability.json`` then carries ``nothing_recorded: true``, and a mocked replay's
``fidelity`` block carries ``recorded_call_substitution_exercised: false``: no recorded
call was served, so none was checked. Both are optional and additive, and both are
*coverage* facts: neither changes a verdict, an exit code or any other field, and neither
says that nothing else ran.

Absent means unknown, never the opposite: a capsule written before the field existed, a
replay whose launched process was not observed, and a replay refused before it ran carry
no value.

The end-to-end tests capture and replay real Python processes through the CLI. The unit
tests pin the rules' edges on ``assess``, ``describe``, ``Fidelity`` and the schemas.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay import _replayability_summary as rs
from novafabric.replay._fidelity import (
    VERDICT_FAITHFUL,
    Fidelity,
    FidelityCheck,
    served_recorded_call,
)

runner = CliRunner()
REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "tests" / "fixtures" / "replay-verdict-coverage"
FIELD = "recorded_call_substitution_exercised"
NOT_SERVED_LINE = "recorded calls: none were served"
OLD_LINE = "would serve every recorded call"


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    for var in ("FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(var, raising=False)
    paths = {name: tmp_path / name for name in ("work", "runs", "replays")}
    for path in paths.values():
        path.mkdir()
    monkeypatch.chdir(paths["work"])
    return paths


def _script(box: dict[str, Path], body: str, name: str = "agent.py") -> str:
    script = box["work"] / name
    script.write_text(body)
    return str(script)


def _capture(box: dict[str, Path], *command: str) -> tuple[Path, Any]:
    before = set(box["runs"].iterdir())
    result = runner.invoke(app, ["capture", "--output-dir", str(box["runs"]), *command])
    (capsule,) = [p for p in set(box["runs"].iterdir()) - before if (p / "capsule.yaml").exists()]
    return capsule, result


def _replay(box: dict[str, Path], capsule: Path, *args: str) -> tuple[Any, dict[str, Any]]:
    before = set(box["replays"].iterdir())
    result = runner.invoke(
        app, ["replay", str(capsule), "-o", str(box["replays"]), "--require-faithful", *args]
    )
    (replay_dir,) = set(box["replays"].iterdir()) - before
    return result, yaml.safe_load((replay_dir / "replay_result.yaml").read_text())


def _replayability(capsule: Path) -> dict[str, Any]:
    doc = json.loads((capsule / "replayability.json").read_text())
    assert isinstance(doc, dict)
    return doc


# --------------------------------------------------------------------- end to end: nothing recorded


@pytest.mark.parametrize(
    "body",
    ["print('answer: 42')\n", "open('out.txt', 'w').write('42')\n"],
    ids=["stdout", "file"],
)
def test_a_compared_run_that_recorded_no_call_says_no_call_was_substituted(
    box: dict[str, Path], body: str
) -> None:
    capsule, captured = _capture(box, sys.executable, _script(box, body))
    doc = _replayability(capsule)
    assert doc["nothing_recorded"] is True
    assert (doc["replayable"], doc["strict_mocked"]) == ("full", "start")  # unchanged
    assert doc["model_calls"]["recorded"] == 0 and doc["tool_calls"]["recorded"] == 0
    assert OLD_LINE not in captured.output
    assert "nothing was recorded" in captured.output

    result, replay = _replay(box, capsule)
    fidelity = replay["fidelity"]
    assert fidelity["verdict"] == VERDICT_FAITHFUL, fidelity  # the verdict is unchanged
    assert fidelity[FIELD] is False
    assert result.exit_code == 0, result.output  # and so is the exit code under --require-faithful
    assert NOT_SERVED_LINE in result.output
    assert "not a safety claim" in result.output


def test_a_run_with_nothing_to_compare_is_still_not_compared_and_says_so(
    box: dict[str, Path],
) -> None:
    capsule, _ = _capture(box, sys.executable, _script(box, ""))
    assert _replayability(capsule)["nothing_recorded"] is True
    result, replay = _replay(box, capsule)
    assert replay["fidelity"]["verdict"] == "not_compared"
    assert replay["fidelity"][FIELD] is False
    assert result.exit_code == 4, result.output  # unchanged: the gate is the verdict alone


# --------------------------------------------------------------------- end to end: not observed


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_replay_whose_process_was_not_observed_carries_no_value(box: dict[str, Path]) -> None:
    capsule, _ = _capture(box, "bash", "-c", "echo hi")
    result, replay = _replay(box, capsule)
    assert replay["fidelity"]["verdict"] == "not_compared"
    assert FIELD not in replay["fidelity"], "unknown must not read as false"
    assert result.exit_code == 4
    assert NOT_SERVED_LINE not in result.output


def test_python_without_the_site_hooks_carries_no_value(box: dict[str, Path]) -> None:
    child = _script(box, "print('done')\n", "child.py")
    parent = _script(
        box, "import subprocess, sys\nsubprocess.run([sys.executable, sys.argv[1]], check=True)\n"
    )
    capsule, _ = _capture(box, sys.executable, "-I", parent, child)
    _, replay = _replay(box, capsule)
    assert FIELD not in replay["fidelity"]


def test_a_replay_refused_before_it_ran_carries_no_value(box: dict[str, Path]) -> None:
    capsule, _ = _capture(box, sys.executable, _script(box, "print('x')\n"))
    (capsule / "capsule.yaml").write_text("not: [valid")  # unreadable manifest: refused
    result = runner.invoke(
        app, ["replay", str(capsule), "-o", str(box["replays"]), "--require-faithful"]
    )
    assert result.exit_code != 0
    for replay_dir in box["replays"].iterdir():
        doc = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
        assert FIELD not in (doc.get("fidelity") or {})


# --------------------------------------------------------------------- end to end: calls were served

_SERVED_AGENT = r"""
import json, os
import httpx, openai

def handler(request):
    body = json.loads(request.content or b"{}")
    prompt = (body.get("messages") or [{}])[-1].get("content")
    data = {"id": "r1", "object": "chat.completion", "created": 0, "model": "gpt-x",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "a:" + str(prompt)}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
    return httpx.Response(200, json=data)

http_client = httpx.Client(transport=httpx.MockTransport(handler))
client = openai.OpenAI(api_key="sk-test-not-a-key", base_url="http://model.invalid/v1",
                       http_client=http_client)
answers = [client.chat.completions.create(
    model="gpt-x", messages=[{"role": "user", "content": p}]).choices[0].message.content
    for p in ("q1", "q2")]
if os.environ.get("SUB_EXTRA"):
    http_client.post("http://model.invalid/v1/chat/completions",
                     json={"model": "gpt-x", "messages": [{"role": "user", "content": "extra"}]})
print("answers:", answers)
"""


@pytest.fixture
def served(box: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> Path:
    pytest.importorskip("openai")
    monkeypatch.delenv("SUB_EXTRA", raising=False)
    capsule, captured = _capture(box, sys.executable, _script(box, _SERVED_AGENT))
    assert captured.exit_code == 0, captured.output
    return capsule


def test_a_replay_that_served_recorded_calls_says_so_and_prints_no_note(
    box: dict[str, Path], served: Path
) -> None:
    doc = _replayability(served)
    assert "nothing_recorded" not in doc  # a capsule with calls never carries it
    assert doc["model_calls"]["recorded"] == 2
    result, replay = _replay(box, served)
    assert replay["fidelity"][FIELD] is True
    assert replay["fidelity"]["verdict"] == VERDICT_FAITHFUL
    assert result.exit_code == 0, result.output
    assert NOT_SERVED_LINE not in result.output


def test_the_field_is_not_a_safety_claim_an_extra_live_call_stays_not_faithful(
    box: dict[str, Path], served: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control: the field is true and the replay is still not faithful."""
    monkeypatch.setenv("SUB_EXTRA", "1")
    result, replay = _replay(box, served)
    assert replay["fidelity"][FIELD] is True  # recorded calls WERE substituted
    assert replay["fidelity"]["verdict"] != VERDICT_FAITHFUL, replay["fidelity"]
    assert result.exit_code == 4, result.output  # the verdict alone gates, not the field


# --------------------------------------------------------------------- unit: the replay-side rule


def _events(*kinds: str) -> list[dict[str, Any]]:
    return [{"event": kind} for kind in kinds]


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([], False),
        (_events("model_request", "tool_live", "network_connect"), False),
        (_events("model_served"), True),
        (_events("tool_mocked"), True),
        (_events("model_request", "model_served", "tool_mocked"), True),
        ([{"event": None}, {}], False),
    ],
)
def test_served_recorded_call_reads_the_served_events(
    events: list[dict[str, Any]], expected: bool
) -> None:
    assert served_recorded_call(events) is expected


def _fidelity(value: bool | None) -> dict[str, Any]:
    fid = Fidelity(
        verdict=VERDICT_FAITHFUL,
        checks=[FidelityCheck("exit_code", True, 0, 0)],
        recorded_call_substitution_exercised=value,
    )
    return fid.as_dict()


def test_the_fidelity_block_names_the_field_only_when_it_is_known() -> None:
    assert FIELD not in _fidelity(None)
    assert _fidelity(True)[FIELD] is True
    assert _fidelity(False)[FIELD] is False
    for value in (None, True, False):  # nothing else in the block moves
        assert {k: v for k, v in _fidelity(value).items() if k != FIELD} == _fidelity(None)


def test_the_field_never_enters_the_signed_re_performance_facet() -> None:
    """The facet is verdict + check rows, so every digest and attestation is unchanged."""
    from novafabric.evidence.reperformance import _fidelity_facet

    plain = _fidelity_facet(SimpleNamespace(fidelity=_fidelity(None)))  # type: ignore[arg-type]
    for value in (True, False):
        assert _fidelity_facet(SimpleNamespace(fidelity=_fidelity(value))) == plain  # type: ignore[arg-type]
    assert plain is not None and FIELD not in json.dumps(plain)


# --------------------------------------------------------------------- unit: the capture-side rule


def _cli_manifest(**over: Any) -> dict[str, Any]:
    return {
        "run_id": "01KTESTAAAAAAAAAAAAAAAAAAA",
        "status": "success",
        "command": ["python", "agent.py"],
        "capture_mode": "cli-wrapper",
        "exit_code": 0,
        **over,
    }


def _openai_record() -> dict[str, Any]:
    return {
        "model_call_id": "m-1",
        "gen_ai.system": "openai",
        "status": "success",
        "gen_ai.response.choices": [{"index": 0, "message": {"content": "hi"}}],
    }


def test_an_empty_inventory_read_completely_is_nothing_recorded() -> None:
    summary = rs.assess(_cli_manifest(), [], [])
    assert summary.as_dict()["nothing_recorded"] is True
    assert summary.replayable == "full" and summary.strict_mocked == "start"
    assert summary.reasons == ()


def test_a_recorded_call_never_leaves_nothing_recorded_set() -> None:
    assert "nothing_recorded" not in rs.assess(_cli_manifest(), [_openai_record()], []).as_dict()
    tool = {
        "tool_call_id": "t-1",
        "tool_name": "t",
        "transport": "python",
        "mutation_class": "read-only",
        "arguments": {},
        "status": "success",
    }
    doc = rs.assess(_cli_manifest(), [], [tool]).as_dict()
    assert doc["tool_calls"]["recorded"] == 1
    assert "nothing_recorded" not in doc


def test_a_dropped_model_call_means_the_inventory_is_not_known_to_be_empty() -> None:
    summary = rs.assess(_cli_manifest(), [], [], unrecorded_model_calls=1)
    doc = summary.as_dict()
    assert "nothing_recorded" not in doc
    assert doc["replayable"] == "partial"  # unchanged behaviour


def test_an_adapter_capsule_is_never_nothing_recorded() -> None:
    manifest = _cli_manifest(capture_mode="sdk-decorator")
    assert "nothing_recorded" not in rs.assess(manifest, [], []).as_dict()


def test_the_capture_line_says_nothing_was_recorded_only_for_that_case() -> None:
    empty = rs.assess(_cli_manifest(), [], []).as_dict()
    line = rs.describe(empty)
    assert OLD_LINE not in line and "nothing was recorded" in line
    assert "does not check that the workload made none" in line
    served_doc = rs.assess(_cli_manifest(), [_openai_record()], []).as_dict()
    assert rs.describe(served_doc) == (f"replay: strict mocked replay {OLD_LINE} (1 model, 0 tool)")
    # a legacy document (written before the field) keeps its old line exactly
    legacy = {k: v for k, v in empty.items() if k != "nothing_recorded"}
    assert rs.describe(legacy) == f"replay: strict mocked replay {OLD_LINE} (0 model, 0 tool)"


def test_a_value_other_than_true_is_not_read_as_nothing_recorded() -> None:
    doc = rs.assess(_cli_manifest(), [], []).as_dict()
    for bogus in (False, "true", 1, None):
        assert OLD_LINE in rs.describe({**doc, "nothing_recorded": bogus})


# --------------------------------------------------------------------- golden fixtures and schemas


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.mark.parametrize(
    "name",
    ["replayability-nothing-recorded.valid.json", "replayability-legacy.valid.json"],
)
def test_valid_replayability_fixtures_parse(name: str) -> None:
    doc = rs.parse_replayability(_fixture(name))
    assert doc["schema"] == rs.REPLAYABILITY_SCHEMA


def test_the_two_valid_replayability_fixtures_differ_by_the_one_key() -> None:
    new = json.loads(_fixture("replayability-nothing-recorded.valid.json"))
    old = json.loads(_fixture("replayability-legacy.valid.json"))
    assert new.pop("nothing_recorded") is True
    assert new == old


@pytest.mark.parametrize(
    "name", sorted(p.name for p in FIXTURES.glob("replayability-*.invalid.json"))
)
def test_invalid_replayability_fixtures_are_refused(name: str) -> None:
    with pytest.raises(rs.InvalidReplayabilityError, match="nothing_recorded"):
        rs.parse_replayability(_fixture(name))


def _fidelity_schema() -> dict[str, Any]:
    schema = json.loads((REPO / "schemas" / "replay-result.schema.json").read_text())
    sub = schema["properties"]["fidelity"]
    assert isinstance(sub, dict)
    return sub


@pytest.mark.parametrize("name", sorted(p.name for p in FIXTURES.glob("fidelity-*.valid.json")))
def test_valid_fidelity_fixtures_validate(name: str) -> None:
    jsonschema.validate(json.loads(_fixture(name)), _fidelity_schema())


@pytest.mark.parametrize("name", sorted(p.name for p in FIXTURES.glob("fidelity-*.invalid.json")))
def test_invalid_fidelity_fixtures_are_refused_by_the_schema(name: str) -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(json.loads(_fixture(name)), _fidelity_schema())


def test_the_schema_text_says_the_field_is_coverage_not_safety() -> None:
    text = _fidelity_schema()["properties"][FIELD]["description"]
    assert "coverage" in text.lower() and "not a safety claim" in text
    assert "absent" in text  # unknown is not false
    assert FIELD not in _fidelity_schema().get("required", [])


def test_the_adapter_capture_mode_is_the_one_the_fidelity_rule_uses() -> None:
    from novafabric.replay import _fidelity

    assert rs._ADAPTER_CAPTURE_MODE == _fidelity._ADAPTER_CAPTURE_MODE


# --------------------------------------------------------------------- dispatcher not installed


def _dispatcher_verdict(tmp_path: Path, *, install_failed: bool) -> Fidelity:
    """Fidelity of a replay whose launched process was observed (so the field is knowable)."""
    import yaml as _yaml
    from _observed_launch import OBSERVED_LAUNCH, root_events

    from novafabric.replay._contract import summarize
    from novafabric.replay._fidelity import compute_fidelity

    capsule = tmp_path / "capsule"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_bytes(b"hi\n")
    (capsule / "capsule.yaml").write_text(
        _yaml.safe_dump({"run_id": "R1", "capture_mode": "cli-wrapper", "exit_code": 0})
    )
    events = root_events()
    if install_failed:
        events.append({"event": "install_failed", "pid": 1, "error": "ImportError: x"})
    report = summarize(
        [],
        [],
        events,
        divergence_policy="fail",
        substitute_tools=True,
        launched_program=OBSERVED_LAUNCH,
    )
    return compute_fidelity(
        capsule_dir=capsule,
        manifest=_yaml.safe_load((capsule / "capsule.yaml").read_text()),
        model_calls=[],
        tool_calls=[],
        events=events,
        report=report,
        exit_code=0,
        run_error=None,
        stdout=b"hi\n",
        stderr=b"",
        replay_capsule=None,
    )


def test_a_dispatcher_that_was_not_installed_writes_no_substitution_value(
    tmp_path: Path,
) -> None:
    """The process was observed, yet nothing was substituted because nothing could be: the
    run is ``failed`` and the field is absent, never ``false``."""
    healthy = _dispatcher_verdict(tmp_path / "ok", install_failed=False).as_dict()
    assert healthy[FIELD] is False  # the same observed launch, nothing served: knowable
    failed = _dispatcher_verdict(tmp_path / "failed", install_failed=True).as_dict()
    assert failed["verdict"] == "failed"
    assert "dispatcher could not be installed" in failed["reason"]
    assert FIELD not in failed
