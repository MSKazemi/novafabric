"""Guard: the dashboard CommandsTab must mirror the complete `nova` CLI.

The dashboard ships a generated command registry
(`ui/dashboard/src/components/dashboard/commands/generatedCommands.ts`) produced by
`ui/dashboard/scripts/gen-command-registry.py` from the live Typer app. This test fails
if the checked-in file is not exactly what the generator writes — a command, an option
or a help text changed without regenerating the registry — so "every CLI capability is in the
dashboard" stays true over time.

Regenerate with:
    uv run python ui/dashboard/scripts/gen-command-registry.py
"""
from __future__ import annotations

import difflib
import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from novafabric.cli.introspect import (
    command_paths,
    root_command,
    subcommands,
    walk_commands,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATED_TS = (
    REPO_ROOT / "ui/dashboard/src/components/dashboard/commands/generatedCommands.ts"
)
CURATED_TS = GENERATED_TS.with_name("commandRegistry.ts")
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


def _curated_offenders(text: str) -> tuple[int, list[str]]:
    """How many curated entries *text* holds, and what they name that the CLI lacks.

    The dashboard drops such an option before it shows the command, so nobody sees it
    there; the description beside it is shown, and was wrong in the same entries.
    """
    gen = _generator()
    root = root_command()  # slow: built once, not per entry
    table = text.split("const CURATED_COMMANDS", 1)[1].split("\n];\n", 1)[0]
    blocks = re.split(r"\n  \{\n    id: ", table)[1:]
    offenders: list[str] = []
    for block in blocks:
        name = re.search(r"\n    name: '([^']+)'", block)
        assert name, block[:80]
        node: Any = root
        for word in name[1].split()[1:]:
            node = (subcommands(node) or {}).get(word)
        if node is None:
            offenders.append(f"{name[1]}: no such command")
            continue
        real = [f for f in map(gen.make_field, node.params) if f]
        options = {f["flag"]: f for f in real if not f.get("positional")}
        arguments: list[str] = []
        for field in re.split(r"\{\s*key: ", block)[1:]:
            key = field.split("'")[1]
            if "positional: true" in field:
                arguments.append(key)
                continue
            own_flag = re.search(r"\bflag: '([^']+)'", field)
            flag = own_flag[1] if own_flag else f"--{key}"
            if "runnerOption: true" in field:
                flag = "--runner-option"
            option = options.get(flag)
            if option is None:
                offenders.append(f"{name[1]}: no option {flag}")
                continue
            choices = re.search(r"\boptions: \[([^\]]*)\]", field)
            if choices and "options" in option:
                wrong = set(re.findall(r"'([^']*)'", choices[1])) - set(option["options"])
                offenders += [f"{name[1]}: {flag} does not accept {w}" for w in sorted(wrong)]
        taken = [f["key"] for f in real if f.get("positional")]
        if arguments != taken:
            offenders.append(f"{name[1]}: arguments {arguments}, the CLI takes {taken}")
    return len(blocks), offenders


def test_curated_entries_name_only_what_the_command_has() -> None:
    text = CURATED_TS.read_text(encoding="utf-8")
    count, offenders = _curated_offenders(text)
    assert count == len(re.findall(r"\n    name: 'nova ", text)) > 0, "the guard is inert"
    assert offenders == []


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        ("name: 'nova diff', fields: [{ key: 'format', type: 'text' }]", "no option --format"),
        ("name: 'nova diff', fields: [{ key: 'run-a', positional: true }]", "arguments ['run-a']"),
        ("name: 'nova replay', fields: [{ key: 'mode', options: ['x'] }]", "does not accept x"),
        ("name: 'nova no-such-command'", "no such command"),
    ],
)
def test_a_wrong_curated_entry_is_found(entry: str, reason: str) -> None:
    text = f"const CURATED_COMMANDS = [\n  {{\n    id: 'x',\n    {entry}\n  }},\n];\n"
    assert any(reason in offender for offender in _curated_offenders(text)[1])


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


def test_the_checked_in_file_is_what_the_generator_writes() -> None:
    """Any drift counts: a changed help text, type or default leaves every name as it was."""
    gen = _generator()
    drift = list(
        difflib.unified_diff(
            GENERATED_TS.read_text(encoding="utf-8").splitlines(keepends=True),
            gen.render(gen.build_commands()).splitlines(keepends=True),
            "checked in",
            "generated",
            n=0,
        )
    )
    assert not drift, (
        "regenerate with `uv run python ui/dashboard/scripts/gen-command-registry.py`:\n"
        + "".join(drift[:20])
    )


#: Options the CLI keeps only to refuse them; a form must not offer one.
_REFUSED_OPTIONS = {("nova rebuild-metadata-db", "--data-dir")}


def _cli_parameters(command: Any, path: str) -> list[tuple[str, bool]]:
    """``(name, required)`` of each parameter, read from the command and not the generator."""
    found = []
    for p in command.params:
        if p.param_type_name == "argument":
            name = p.name.replace("_", "-")
        else:
            name = next((o for o in p.opts if o.startswith("--")), p.opts[0])
        if (path, name) not in _REFUSED_OPTIONS:
            found.append((name, bool(p.required)))
    return found


def test_every_parameter_of_a_command_is_in_its_form() -> None:
    forms = {
        f"nova {row[0]}": [
            (name, bool(extra and extra[0].get("required"))) for name, _hint, *extra in row[3]
        ]
        for row in _rows(GENERATED_TS.read_text(encoding="utf-8"))
    }
    differing = {
        path: {"cli": _cli_parameters(command, path), "form": forms.get(path)}
        for path, command in walk_commands()
        if _cli_parameters(command, path) != forms.get(path)
    }
    assert differing == {}


def test_every_default_on_flag_can_be_switched_off() -> None:
    """A form that starts an option on must write its off flag when the user clears it."""
    off = {
        (f"nova {row[0]}", name): extra[0].get("offFlag")
        for row in _rows(GENERATED_TS.read_text(encoding="utf-8"))
        for name, _hint, *extra in row[3]
        if extra and extra[0].get("type") == "toggle" and extra[0].get("defaultValue") == "true"
    }
    cli = {
        (path, p.opts[0]): next((o for o in p.secondary_opts if o.startswith("--")), None)
        for path, command in walk_commands()
        for p in command.params
        if getattr(p, "is_flag", False) and p.default is True
    }
    assert cli, "no default-on flag found: the guard is inert"
    assert off == cli


def test_only_the_root_has_a_version_flag_that_no_form_shows() -> None:
    """``nova --version`` belongs to the root, which has no form of its own."""
    assert any("--version" in p.opts for p in root_command().params)
    assert "nova" not in _registry_command_names()
