"""The shared runner keeps the command tree and nothing else from one call to the next."""

from __future__ import annotations

from typing import Annotated
from unittest import mock

import typer
from typer.testing import CliRunner

from novafabric.cli.main import app as nova
from replay.fidelity._cli_runner import OneTreeRunner


def _app() -> typer.Typer:
    app = typer.Typer()

    @app.command()
    def show(
        name: str = "default",
        tag: Annotated[list[str] | None, typer.Option()] = None,
        loud: Annotated[bool, typer.Option("--loud")] = False,
    ) -> None:
        typer.echo(f"{name} {tag or []} {loud}")
        raise typer.Exit(code=3 if loud else 0)

    @app.command()
    def other() -> None:
        typer.echo("other")

    return app


def test_the_tree_is_built_once_and_no_option_outlives_its_call() -> None:
    app, runner = _app(), OneTreeRunner()
    calls = (
        ["show", "--name", "a", "--tag", "x", "--tag", "y", "--loud"],
        ["show"],
        ["show", "--no-such-option"],
        ["other"],
        ["show", "--tag", "z"],
    )
    expected = [CliRunner().invoke(app, call) for call in calls]
    with mock.patch("typer.main.get_command", wraps=typer.main.get_command) as build:
        got = [runner.invoke(app, call) for call in calls]
    assert build.call_count == 1
    assert [(r.exit_code, r.output) for r in got] == [(r.exit_code, r.output) for r in expected]
    assert got[0].output == "a ['x', 'y'] True\n" and got[1].output == "default [] False\n"


def test_another_app_gets_its_own_tree() -> None:
    runner, second = OneTreeRunner(), typer.Typer()

    @second.command()
    def only() -> None:
        typer.echo("second")

    assert runner.invoke(_app(), ["other"]).output == "other\n"
    assert runner.invoke(second, []).output == "second\n"


def test_nova_answers_the_same_from_a_used_tree() -> None:
    runner = OneTreeRunner()
    refused = ["replay", "no-such-capsule", "--permissive", "--require-faithful"]
    first = runner.invoke(nova, refused)
    assert first.exit_code != 0
    for call in (["replay", "--help"], refused):
        used, fresh = runner.invoke(nova, call), CliRunner().invoke(nova, call)
        assert (used.exit_code, used.output) == (fresh.exit_code, fresh.output)
