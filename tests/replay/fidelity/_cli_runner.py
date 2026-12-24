"""A ``CliRunner`` that builds the ``nova`` command tree once per test process.

``typer.testing.CliRunner.invoke`` converts the whole Typer app, about 400 commands, on
every call. A ``nova`` process does it once. The replay corpus makes some 170 calls, and the
rebuilding was most of the time it spent outside the workloads. The parsed values live in a
context made for each call, not in the tree, so a call sees nothing of the one before
(``test_cli_runner.py`` holds that).
"""

from __future__ import annotations

from typing import Any
from unittest import mock

import typer
import typer.testing


class OneTreeRunner(typer.testing.CliRunner):
    """``CliRunner`` for one app at a time, whose command tree is kept between calls."""

    def __init__(self) -> None:
        super().__init__()
        self._app: typer.Typer | None = None
        self._tree: Any = None

    def invoke(self, app: typer.Typer, *args: Any, **kwargs: Any) -> typer.testing.Result:
        if self._app is not app:
            self._app, self._tree = app, typer.main.get_command(app)
        with mock.patch.object(typer.testing, "_get_command", lambda _app: self._tree):
            return super().invoke(app, *args, **kwargs)


#: Shared by the replay tests: one tree for the process, not one per module.
runner = OneTreeRunner()
