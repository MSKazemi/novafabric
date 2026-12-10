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

import re
from pathlib import Path

import pytest

from novafabric.cli.introspect import command_paths

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATED_TS = (
    REPO_ROOT / "ui/dashboard/src/components/dashboard/commands/generatedCommands.ts"
)


def _cli_command_paths() -> set[str]:
    """Every runnable `nova …` command path (leaf commands, excluding hidden)."""
    return command_paths()


def _registry_command_names() -> set[str]:
    text = GENERATED_TS.read_text(encoding="utf-8")
    # Each generated def carries a `"name": "nova …"` line.
    return set(re.findall(r'"name":\s*"(nova [^"]+)"', text))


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
    text = GENERATED_TS.read_text(encoding="utf-8")
    assert re.findall(r'"defaultValue": "([A-Z]\w*\.\w+)"', text) == []
