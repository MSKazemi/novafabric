"""Guard: every top-level ``nova`` command sits in exactly one ``--help`` panel.

``cli/help_panels.py`` groups the root help into panels. These tests make a new
top-level command without a panel a test failure (instead of a command that
quietly lands in a stray ``Commands`` box), reject a name listed in two panels
or a stale entry, and pin that the grouping changes placement only: the set of
command names, their ``hidden`` flags and every sub-command's own ``--help``
stay as registered.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import typer
from typer.testing import CliRunner

from novafabric.cli.help_panels import (
    HELP_PANELS,
    apply_help_panels,
    help_panel_of,
    order_by_panel,
    panel_for,
)
from novafabric.cli.introspect import root_command, top_level_command_names

_TITLES = [title for title, _ in HELP_PANELS]
_LISTED = [name for _, names in HELP_PANELS for name in names]


def _unpaneled(root: Any) -> list[str]:
    """Visible top-level commands that the root help would show under no panel."""
    return sorted(
        name
        for name, command in root.commands.items()
        if not getattr(command, "hidden", False) and help_panel_of(command) not in _TITLES
    )


def test_panel_titles_are_unique_and_non_empty() -> None:
    assert len(_TITLES) == len(set(_TITLES))
    assert all(title.strip() for title in _TITLES)
    # Rich reads `[...]` as markup; a bracket in a title would break `nova --help`.
    assert not any("[" in title for title in _TITLES)
    assert all(names for _, names in HELP_PANELS)


def test_no_command_is_listed_in_two_panels() -> None:
    twice = sorted(name for name, count in Counter(_LISTED).items() if count > 1)
    assert not twice, f"listed in more than one help panel: {twice}"


def test_every_visible_top_level_command_has_exactly_one_panel() -> None:
    missing = _unpaneled(root_command())
    assert not missing, (
        f"{len(missing)} top-level command(s) have no help panel: {missing}. "
        "Add each one to exactly one panel in src/novafabric/cli/help_panels.py "
        "(and to the matching row in docs/cli-reference.md)."
    )


def test_every_panel_entry_names_a_registered_command() -> None:
    registered = top_level_command_names(include_hidden=True)
    stale = sorted(set(_LISTED) - registered)
    assert not stale, f"help panels name command(s) the CLI does not register: {stale}"


def test_the_panel_table_is_exactly_the_command_set() -> None:
    """Grouping adds, drops and renames nothing: the table and the CLI agree."""
    assert set(_LISTED) == top_level_command_names()


def test_the_root_lists_every_command_once() -> None:
    root = root_command()
    listed = root.list_commands(typer.Context(root))
    assert sorted(listed) == sorted(root.commands)
    assert listed == order_by_panel(root.commands)


def test_the_built_panel_matches_the_table() -> None:
    root = root_command()
    for name, command in root.commands.items():
        assert help_panel_of(command) == panel_for(name), name


def test_root_help_shows_the_panels_in_table_order() -> None:
    from novafabric.cli.main import app

    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    positions = [result.output.find(f"─ {title} ─") for title in _TITLES]
    assert all(p >= 0 for p in positions), dict(zip(_TITLES, positions, strict=True))
    assert positions == sorted(positions)
    # Nothing falls through to Typer's default panel.
    assert "─ Commands ─" not in result.output


def test_order_by_panel_puts_unknown_names_last_in_their_order() -> None:
    first_title, first_names = HELP_PANELS[0]
    last_title, last_names = HELP_PANELS[-1]
    shuffled = ["zz-new", last_names[0], "aa-new", first_names[1], first_names[0]]
    assert order_by_panel(shuffled) == [
        first_names[0],
        first_names[1],
        last_names[0],
        "zz-new",
        "aa-new",
    ]
    assert panel_for(first_names[0]) == first_title
    assert panel_for(last_names[0]) == last_title
    assert panel_for("zz-new") is None


def _toy_app() -> typer.Typer:
    """A small app reusing two real names, plus one name no panel lists."""
    app = typer.Typer()
    known_command = HELP_PANELS[0][1][0]
    known_group = HELP_PANELS[-1][1][0]

    @app.command(known_command, help="A known leaf.")
    def _leaf(flag: bool = typer.Option(False, "--flag", help="A flag.")) -> None:
        typer.echo(f"flag={flag}")

    @app.command("brand-new-command", hidden=False, help="Not in any panel.")
    def _new() -> None:
        typer.echo("new")

    sub = typer.Typer(help="A known group.")

    @sub.command("child")
    def _child() -> None:
        typer.echo("child")

    app.add_typer(sub, name=known_group)
    return app


def test_a_new_command_without_a_panel_is_reported() -> None:
    """Guard the guard: the coverage check must catch an unpaneled command."""
    app = _toy_app()
    apply_help_panels(app)
    root = typer.main.get_command(app)
    assert _unpaneled(root) == ["brand-new-command"]


def test_applying_panels_changes_placement_only() -> None:
    app = _toy_app()
    runner = CliRunner()
    before_root = typer.main.get_command(app)
    before = {
        name: (cmd.hidden, cmd.help, [p.opts for p in cmd.params])
        for name, cmd in before_root.commands.items()
    }
    sub_help_before = {
        name: runner.invoke(app, [name, "--help"]).output for name in before_root.commands
    }

    apply_help_panels(app)

    after_root = typer.main.get_command(app)
    after = {
        name: (cmd.hidden, cmd.help, [p.opts for p in cmd.params])
        for name, cmd in after_root.commands.items()
    }
    assert after == before
    for name, output in sub_help_before.items():
        assert runner.invoke(app, [name, "--help"]).output == output, name
    assert help_panel_of(after_root.commands[HELP_PANELS[0][1][0]]) == HELP_PANELS[0][0]
    assert help_panel_of(after_root.commands[HELP_PANELS[-1][1][0]]) == HELP_PANELS[-1][0]
    # Typer keeps an unset panel as a DefaultPlaceholder; either form means "none".
    assert help_panel_of(after_root.commands["brand-new-command"]) is None


def test_help_panel_of_treats_a_typer_placeholder_as_unset() -> None:
    from typer.models import DefaultPlaceholder

    class _Command:
        def __init__(self, panel: object) -> None:
            self.rich_help_panel = panel

    assert help_panel_of(_Command(DefaultPlaceholder(None))) is None
    assert help_panel_of(_Command(None)) is None
    assert help_panel_of(object()) is None
    assert help_panel_of(_Command(DefaultPlaceholder("Setup & diagnostics"))) == (
        "Setup & diagnostics"
    )
    assert help_panel_of(_Command("Setup & diagnostics")) == "Setup & diagnostics"
