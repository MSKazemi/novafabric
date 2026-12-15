"""Every surface that offers ``faithful`` says it rests on positive evidence.

A zero count of live calls is not evidence: the verdict needs a launched Python process
the replay observed and something beyond the exit code compared. These assertions pin
the statements a reader sees, and that no page keeps the claim the rule removed (that a
command that is not Python can read ``faithful``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._contract import NETWORK_CALL_SURFACE
from novafabric.replay._fidelity import REQUIRED_CHECKS

_ROOT = Path(__file__).resolve().parents[2]
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

runner = CliRunner()


def _flat(text: str) -> str:
    plain = _ANSI.sub("", text).replace("│", " ").replace("`", "").replace("**", "")
    return " ".join(plain.split())


def _page(path: str) -> str:
    return _flat((_ROOT / path).read_text(encoding="utf-8"))


def test_the_new_checks_are_required() -> None:
    assert {"observation", "outcome_evidence"} <= set(REQUIRED_CHECKS)


@pytest.mark.parametrize("phrase", [
    "faithful needs positive evidence",
    "not a shell, env or uv run wrapper",
    "something beyond the exit code was compared",
])
def test_the_help_states_the_rule(phrase: str) -> None:
    result = runner.invoke(app, ["replay", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert phrase in _flat(result.output)


_PAGES = {
    "docs/architecture/replay-modes.md": (
        "What faithful covers (the supported scope)",
        "Zero counted live calls is not evidence by itself",
        "does not mean that nothing else ran or was contacted",
        "no independent party has evaluated these claims",
        # The strict contract: what an earlier page said was not followed is now compared.
        "An unchecked required comparison never passes",
        "the file itself moved; it is compared where it went",
        "A tool answered from the capsule does not run",
        "A file the replay opened and left as it found it is not compared",
        "Nothing is excluded for its name, or because it was deleted",
        "What is not observed",
    ),
    "docs/cli-reference.md": ("A zero count of live calls is never enough by itself",),
    "docs/faq.md": ("A zero count is not enough",),
    "docs/glossary.md": ("evidence that the launched Python process was observed",),
}


@pytest.mark.parametrize(("path", "phrases"), _PAGES.items())
def test_the_page_states_the_rule(path: str, phrases: tuple[str, ...]) -> None:
    text = _page(path)
    assert [p for p in phrases if p not in text] == [], f"{path} does not say"


@pytest.mark.parametrize("path", sorted(_PAGES))
def test_no_page_says_a_non_python_command_can_read_faithful(path: str) -> None:
    text = _page(path)
    assert "is not observed and can still read faithful" not in text
    assert "non-Python workloads, container and batch runners) is judged" not in text


@pytest.mark.parametrize("directory", [
    "schemas", "src/novafabric/schemas", "ui/dashboard/src/data/schemas",
])
def test_the_schema_copies_state_the_rule(directory: str) -> None:
    schema = json.loads((_ROOT / directory / "replay-result.schema.json").read_text())
    contract = schema["properties"]["replay_contract"]["properties"]
    assert contract["network_call_surface"]["enum"] == [NETWORK_CALL_SURFACE]
    assert contract["launched_process_observed"]["type"] == "boolean"
    check = schema["properties"]["fidelity"]["properties"]["checks"]["items"]["properties"]
    assert check["uncompared_files"]["type"] == "integer"
    assert check["finding"]["enum"] == ["matched", "no_file_effects", "differs", "not_observed"]
    assert check["excluded"]["items"]["required"] == ["path", "rule"]
    verdict = schema["properties"]["fidelity"]["properties"]["verdict"]["description"]
    assert "never for a zero live-call count alone" in verdict
    assert "a recorded file effect not compared" in verdict
    assert "a non-Python workload" not in verdict
