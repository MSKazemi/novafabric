"""The CLI fallback the audit and debug skills name leaves a capsule as it was (#247).

Without the MCP evidence server, both skills tell Claude Code to run ``nova validate`` and
``nova verify`` and say neither changes the capsule. This module runs the commands the
skills name on unsealed, sealed and edited-after-sealing capsules and compares every file
before and after. The last test is the reason the skills forbid ``--write``: with
``--schemas`` it does rewrite evidence, and the same comparison sees it.
No network, model API or Claude Code binary is involved.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app

from .conftest import seal, snapshot

SKILLS = Path(__file__).resolve().parents[2] / "integrations" / "claude-plugin" / "skills"
SKILL_NAMES = ("novafabric-audit", "novafabric-debug")
STATES = ("unsealed", "sealed", "edited")

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A temporary home, and no configured event or alert destination."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / ".novafabric"))
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_SEAL_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    for name in list(os.environ):
        if name.startswith(("NOVA_EVENTS_", "NOVA_ALERTS_")):
            monkeypatch.delenv(name)


def fallback_commands(skill: str) -> set[str]:
    """The ``nova`` subcommands *skill* tells Claude Code to run on a capsule directory."""
    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    return set(re.findall(r"`nova ([a-z-]+) <capsule-dir>`", text))


def build_capsule(runs: Path, work: Path, state: str) -> Path:
    """A captured capsule with a schema-declaring tool call, in one of :data:`STATES`."""
    orchestrator = CaptureOrchestrator(base_dir=runs)
    capsule = orchestrator.run(command=[sys.executable, "-c", "pass"]).capsule_dir
    extension = capsule / "extensions" / "io.test"
    extension.mkdir(parents=True, exist_ok=True)
    (extension / "args.schema.json").write_text(json.dumps({"type": "object"}))
    record = {
        "tool_call_id": "t1",
        "tool_name": "search",
        "arguments": {},
        "arguments_schema_ref": "extensions/io.test/args.schema.json",
    }
    (capsule / "tool-calls.jsonl").write_text(json.dumps(record) + "\n")
    if state != "unsealed":
        seal(capsule, work)
    if state == "edited":
        with (capsule / "model-calls.jsonl").open("a") as fh:
            fh.write("{}\n")
    return capsule


@pytest.mark.parametrize("skill", SKILL_NAMES)
def test_the_skill_names_validate_and_verify_as_its_fallback(skill: str) -> None:
    assert fallback_commands(skill) == {"validate", "verify"}


@pytest.mark.parametrize("state", STATES)
def test_the_fallback_commands_change_no_file_of_the_capsule(
    tmp_path: Path, runs: Path, state: str
) -> None:
    capsule = build_capsule(runs, tmp_path / "seal-work", state)
    before = snapshot(runs)
    exit_codes: dict[str, int] = {}
    for command in sorted(fallback_commands("novafabric-audit")):
        result = runner.invoke(app, [command, str(capsule)])
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert result.output.strip(), command  # it ran and reported
        exit_codes[command] = result.exit_code
        assert snapshot(runs) == before, command
    # A well-formed capsule, so validate went all the way through.
    assert exit_codes["validate"] == 0
    # The seal check really ran: it passes only on the untouched sealed capsule.
    assert exit_codes["verify"] == (0 if state == "sealed" else 1)


def test_validate_with_write_does_rewrite_an_unsealed_capsule(
    tmp_path: Path, runs: Path
) -> None:
    capsule = build_capsule(runs, tmp_path / "seal-work", "unsealed")
    before = snapshot(runs)
    result = runner.invoke(app, ["validate", "--schemas", "--write", str(capsule)])
    assert "backfilled schema_validation verdicts on 1 record(s)" in result.output
    rewritten = f"{capsule.name}/tool-calls.jsonl"
    assert snapshot(runs)[rewritten] != before[rewritten]
