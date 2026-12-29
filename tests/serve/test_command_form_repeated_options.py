"""What the Commands tab writes for a repeatable option is what the CLI reads.

The same fixture is built by the form in
``ui/dashboard/tests/unit/command-form-repeated.test.tsx``. Each command is parsed here
and not run: no workload executes and no file is read.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest
import typer

from novafabric.cli.main import app

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/dashboard/command-form-repeated.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_cli_reads_both_values(case: dict[str, Any]) -> None:
    words = shlex.split(case["command"])
    command: Any = typer.main.get_command(app)
    at = 1
    while hasattr(command, "commands"):
        command = command.commands[words[at]]
        at += 1
    assert " ".join(words[:at]) == case["name"]

    with command.make_context(case["name"], words[at:]) as context:
        read = {
            name: [str(v) for v in value] if isinstance(value, (list, tuple)) else str(value)
            for name, value in context.params.items()
            if name in case["params"]
        }

    assert read == case["params"]


def test_the_fixture_has_a_repeated_option_with_two_values() -> None:
    assert any(
        isinstance(value, list) and len(value) == 2
        for case in CASES
        for value in case["params"].values()
    )
