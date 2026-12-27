"""Session replay reports each turn's fidelity and can require a faithful one.

A ``mocked`` turn is ``reproduced`` when its command exits 0, whatever the output
was. Each mocked turn now also carries the engine's fidelity verdict (ADR-0321),
and ``nova session replay --require-faithful`` gates on it as ``nova replay``
does: exit 4 unless every selected turn is ``faithful``, exit 0 when they are,
and a refused turn keeps its refusal exit code. Without the flag, turn statuses,
the session verdict and the exit code are what they were.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from _help_assert import assert_flag_in_help
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.session import add_member, new_session, replay_session, save_session

runner = CliRunner()

REPO_ROOT = Path(__file__).parents[2]
SCHEMA_PATH = REPO_ROOT / "schemas" / "session-replay-result.schema.json"

#: Prints what SFID_SAY says, so a replay can be made to differ and still exit 0.
AGENT = """
import os, sys
print(os.environ.get("SFID_SAY", "hello"))
sys.exit(int(os.environ.get("SFID_EXIT", "0")))
"""


@pytest.fixture(autouse=True)
def _agent_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SFID_SAY", "SFID_EXIT", "FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(name, raising=False)


def _capture(tmp_path: Path) -> Path:
    """Capture one run of :data:`AGENT`: a turn a replay can be faithful to."""
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT)
    caps = tmp_path / "caps"
    before = set(caps.iterdir()) if caps.exists() else set()
    result = runner.invoke(
        app, ["capture", "--output-dir", str(caps), sys.executable, str(agent)]
    )
    new = [p for p in set(caps.iterdir()) - before if (p / "capsule.yaml").exists()]
    assert len(new) == 1, result.output
    return new[0]


def _uncomparable(tmp_path: Path, run_id: str) -> Path:
    """A hand-made capsule with no recorded output: nothing to compare."""
    capsule = tmp_path / "caps" / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        yaml.dump(
            {
                "schema_version": "1.0.0",
                "run_id": run_id,
                "created_at": "2026-07-15T09:00:00.000000Z",
                "status": "success",
                "command": [sys.executable, "-c", "pass"],
            }
        )
    )
    (capsule / "model-calls.jsonl").write_text("")
    return capsule


def _session(tmp_path: Path, capsules: list[Path]) -> str:
    root = tmp_path / "sessions"
    manifest = new_session(kind="conversation")
    save_session(manifest, root=root)
    for capsule in capsules:
        add_member(manifest, capsule, root=root)
    save_session(manifest, root=root)
    return manifest.session_id


def _cli(tmp_path: Path, session_id: str, *args: str) -> Any:
    return runner.invoke(
        app,
        [
            "session", "replay", session_id,
            "--session-dir", str(tmp_path / "sessions"),
            "--capsule-dir", str(tmp_path / "caps"),
            "--output-dir", str(tmp_path / "replays"),
            *args,
        ],
    )


def _library(tmp_path: Path, session_id: str, **kwargs: Any) -> Any:
    return replay_session(
        session_id,
        root=tmp_path / "sessions",
        capsule_base=tmp_path / "caps",
        base_dir=tmp_path / "replays",
        **kwargs,
    )


def _validate(record: dict[str, Any]) -> None:
    jsonschema.Draft202012Validator(json.loads(SCHEMA_PATH.read_text())).validate(record)


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_a_faithful_turn_says_so_and_passes_the_gate(tmp_path: Path) -> None:
    session_id = _session(tmp_path, [_capture(tmp_path)])

    result = _cli(tmp_path, session_id, "--require-faithful", "--json")

    assert result.exit_code == 0, result.output
    record = json.loads(result.stdout)
    assert [t["fidelity"] for t in record["turns"]] == ["faithful"]
    assert record["whole_session_verdict"] == "reproduced"
    _validate(record)


def test_a_faithful_turn_adds_no_fidelity_line(tmp_path: Path) -> None:
    session_id = _session(tmp_path, [_capture(tmp_path)])

    result = _cli(tmp_path, session_id)

    assert result.exit_code == 0, result.output
    assert "turn 0 fidelity" not in result.output


def test_a_diverged_turn_is_shown_but_changes_nothing_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id = _session(tmp_path, [_capture(tmp_path)])
    monkeypatch.setenv("SFID_SAY", "something else")

    result = _cli(tmp_path, session_id)

    assert result.exit_code == 0, result.output
    assert "turn 0 fidelity: diverged" in _flat(result.output)
    assert "whole_session_verdict: reproduced" in result.output


def test_the_gate_fails_on_a_diverged_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id = _session(tmp_path, [_capture(tmp_path)])
    monkeypatch.setenv("SFID_SAY", "something else")

    result = _cli(tmp_path, session_id, "--require-faithful", "--json")

    assert result.exit_code == 4, result.output
    record = json.loads(result.stdout)  # the gate message must not break the JSON
    assert record["turns"][0]["status"] == "reproduced"
    assert record["turns"][0]["fidelity"] == "diverged"
    assert record["whole_session_verdict"] == "reproduced"
    assert "--require-faithful: turn 0 is diverged" in _flat(result.stderr)
    _validate(record)


def test_the_gate_fails_on_a_turn_that_was_not_compared(tmp_path: Path) -> None:
    session_id = _session(tmp_path, [_uncomparable(tmp_path, "01HZ8T0A00YZ2K7N9DPBYK2W01")])

    default = _cli(tmp_path, session_id)
    gated = _cli(tmp_path, session_id, "--require-faithful")

    assert default.exit_code == 0, default.output
    assert "turn 0 fidelity: not_compared" in _flat(default.output)
    assert gated.exit_code == 4, gated.output
    assert "turn 0 is not_compared" in _flat(gated.output)


def test_a_faithful_replay_of_a_failed_turn_passes_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SFID_EXIT", "3")
    session_id = _session(tmp_path, [_capture(tmp_path)])

    default = _cli(tmp_path, session_id)
    gated = _cli(tmp_path, session_id, "--require-faithful", "--json")

    assert default.exit_code == 1, default.output
    assert gated.exit_code == 0, gated.output
    record = json.loads(gated.stdout)
    assert record["turns"][0]["status"] == "diverged"
    assert record["turns"][0]["fidelity"] == "faithful"
    assert record["whole_session_verdict"] == "diverged"


def test_the_gate_fails_when_a_halt_left_turns_unreplayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SFID_EXIT", "3")
    session_id = _session(tmp_path, [_capture(tmp_path), _capture(tmp_path)])

    halted = _cli(tmp_path, session_id, "--require-faithful")
    continued = _cli(
        tmp_path, session_id, "--require-faithful", "--on-divergence", "continue"
    )

    assert halted.exit_code == 4, halted.output
    assert "1 selected turn(s) not replayed" in _flat(halted.output)
    assert continued.exit_code == 0, continued.output


def test_the_gate_covers_only_the_selected_range(tmp_path: Path) -> None:
    other = _uncomparable(tmp_path, "01HZ8T0A00YZ2K7N9DPBYK2W01")
    session_id = _session(tmp_path, [_capture(tmp_path), other])

    result = _cli(tmp_path, session_id, "--require-faithful", "--to", "0")

    assert result.exit_code == 0, result.output


def test_a_refused_turn_keeps_its_refusal_exit_code(tmp_path: Path) -> None:
    capsule = _uncomparable(tmp_path, "01HZ8T0A00YZ2K7N9DPBYK2W01")
    session_id = _session(tmp_path, [capsule])
    shutil.rmtree(capsule)

    result = _cli(tmp_path, session_id, "--require-faithful", "--json")

    assert result.exit_code == 1, result.output
    record = json.loads(result.stdout)
    assert record["turns"][0]["status"] == "refused"
    assert "fidelity" not in record["turns"][0]  # nothing ran
    _validate(record)


@pytest.mark.parametrize("mode", ["forensic", "semantic", "exact"])
def test_only_mocked_turns_carry_a_fidelity(tmp_path: Path, mode: str) -> None:
    session_id = _session(tmp_path, [_uncomparable(tmp_path, "01HZ8T0A00YZ2K7N9DPBYK2W01")])

    result = _library(tmp_path, session_id, mode=mode)

    assert "fidelity" not in result.to_json_dict()["turns"][0]


@pytest.mark.parametrize(
    "args", [["--mode", "forensic"], ["--mode", "exact"], ["--turn-mode", "0=semantic"]]
)
def test_the_gate_applies_to_mocked_turns_only(tmp_path: Path, args: list[str]) -> None:
    session_id = _session(tmp_path, [_uncomparable(tmp_path, "01HZ8T0A00YZ2K7N9DPBYK2W01")])

    result = _cli(tmp_path, session_id, "--require-faithful", *args)

    assert result.exit_code == 1, result.output
    assert "--require-faithful only applies to --mode mocked" in _flat(result.output)
    assert not (tmp_path / "replays").exists()  # refused before anything ran


def test_help_says_what_reproduced_does_not_check() -> None:
    result = runner.invoke(app, ["session", "replay", "--help"])

    assert result.exit_code == 0
    assert_flag_in_help(result.output, "--require-faithful")
    assert "does not compare" in _flat(result.output)
