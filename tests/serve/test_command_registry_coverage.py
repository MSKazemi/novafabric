"""Guard: the dashboard CommandsTab must mirror the complete `nova` CLI.

The dashboard ships a generated command registry
(`ui/dashboard/src/components/dashboard/commands/generatedCommands.ts`) produced by
`ui/dashboard/scripts/gen-command-registry.py` from the live Typer app. This test fails
if the checked-in file drifts from the CLI — i.e. a command was added or removed
without regenerating the registry — so "every CLI capability is in the
dashboard" stays true over time.

Regenerate with:
    uv run python ui/dashboard/scripts/gen-command-registry.py
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from novafabric.cli.introspect import command_paths

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATED_TS = (
    REPO_ROOT / "ui/dashboard/src/components/dashboard/commands/generatedCommands.ts"
)
GENERATOR = REPO_ROOT / "ui/dashboard/scripts/gen-command-registry.py"


def _generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_command_registry", GENERATOR)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rows(text: str) -> list[Any]:
    """The rows of the generated file, whose only non-JSON is trailing commas."""
    match = re.search(r"CompactCommand\[\] = (\[\n.*?\n\]);\n", text, re.S)
    assert match, "the COMPACT table of generatedCommands.ts was not found"
    rows = json.loads(re.sub(r",\n(\s*\])", r"\n\1", match.group(1)))
    assert isinstance(rows, list)
    return rows


def _cli_command_paths() -> set[str]:
    """Every runnable `nova …` command path (leaf commands, excluding hidden)."""
    return command_paths()


def _registry_command_names() -> set[str]:
    return {f"nova {row[0]}" for row in _rows(GENERATED_TS.read_text(encoding="utf-8"))}


def test_generated_registry_file_exists() -> None:
    assert GENERATED_TS.is_file(), (
        f"{GENERATED_TS} is missing — run "
        "`uv run python ui/dashboard/scripts/gen-command-registry.py`."
    )


def test_every_cli_command_is_in_the_dashboard() -> None:
    cli = _cli_command_paths()
    registry = _registry_command_names()

    missing = sorted(cli - registry)
    assert not missing, (
        f"{len(missing)} CLI command(s) are not surfaced in the dashboard "
        f"CommandsTab: {missing}. Regenerate with "
        "`uv run python ui/dashboard/scripts/gen-command-registry.py`."
    )


def test_no_stale_commands_in_the_dashboard() -> None:
    cli = _cli_command_paths()
    registry = _registry_command_names()

    stale = sorted(registry - cli)
    assert not stale, (
        f"{len(stale)} command(s) in the dashboard registry no longer exist in "
        f"the CLI: {stale}. Regenerate with "
        "`uv run python ui/dashboard/scripts/gen-command-registry.py`."
    )


@pytest.mark.parametrize("_run", [0])
def test_coverage_is_complete(_run: int) -> None:
    """Sanity: the registry covers the full surface (>= 200 commands today)."""
    assert _cli_command_paths() == _registry_command_names()


def test_no_default_is_a_python_enum_repr() -> None:
    """``str(SomeEnum.member)`` is ``SomeEnum.member``, which no option accepts."""
    defaults = [
        extra[0]["defaultValue"]
        for row in _rows(GENERATED_TS.read_text(encoding="utf-8"))
        for _name, _hint, *extra in row[3]
        if extra and "defaultValue" in extra[0]
    ]
    assert defaults, "no default parsed — the guard is inert"
    assert [d for d in defaults if re.fullmatch(r"[A-Z]\w*\.\w+", d)] == []


def test_the_short_form_restores_every_command_of_the_live_cli() -> None:
    gen = _generator()
    commands = gen.build_commands()
    assert [gen.expand_command(row) for row in _rows(gen.render(commands))] == commands


def test_a_command_the_short_form_cannot_hold_is_refused() -> None:
    gen = _generator()
    command = gen.build_commands()[0]
    with pytest.raises(ValueError, match="does not survive the short form"):
        gen.compact_command({**command, "nativeTabNote": "a key the short form has no place for"})


def test_the_checked_in_options_match_the_cli() -> None:
    """Names alone would let a new, renamed or removed option go unnoticed."""
    gen = _generator()
    live = {c["name"]: [f["label"] for f in c["fields"]] for c in gen.build_commands()}
    checked_in = {
        f"nova {row[0]}": [field[0] for field in row[3]]
        for row in _rows(GENERATED_TS.read_text(encoding="utf-8"))
    }
    assert checked_in == live, (
        "regenerate with `uv run python ui/dashboard/scripts/gen-command-registry.py`"
    )
