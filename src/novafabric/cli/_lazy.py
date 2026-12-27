"""Sub-commands that are imported when they are used.

``cli/main.py`` registers more than 170 commands and groups. Importing the module of
each one, and building its options, took longer than most commands run. Here a
registration holds the *name* of the object instead (:func:`lazy`), and
:class:`LazyTyper` imports it when it is needed:

* ``nova <command> …`` imports the module of that command only.
* Everything that shows or walks the whole table (``nova --help``, an unknown command,
  shell completion, ``typer.main.get_command(app)``, ``app.registered_commands``) imports
  all of them, and sees what a plain ``typer.Typer`` would hold.

A command object may also be registered directly, as with any Typer app; its module is
then imported at every start.
"""

from __future__ import annotations

import importlib
import os
import sys
import threading
from collections.abc import Callable
from typing import Any

import typer
from typer.models import CommandInfo, TyperInfo

__all__ = ["LazyTyper", "Ref", "lazy"]

#: Options of the root command itself: they end the run before any sub-command.
_ROOT_ONLY = frozenset({"--version", "-V"})


class Ref:
    """A command function or a sub-app, named by module and attribute.

    ``command()`` and ``add_typer()`` add to the sub-app once it is imported, after
    what its own module registered.
    """

    def __init__(self, target: str) -> None:
        self._target = target
        self._additions: list[Callable[[typer.Typer], None]] = []

    def __repr__(self) -> str:
        return f"lazy({self._target!r})"

    def command(self, name: str, **options: Any) -> Callable[[Any], Any]:
        def register(function: Any) -> Any:
            self._additions.append(lambda app: _add_command(app, name, options, function))
            return function

        return register

    def add_typer(self, sub_app: Any, **options: Any) -> None:
        self._additions.append(lambda app: app.add_typer(_resolve(sub_app), **options))

    def load(self) -> Any:
        module, _, attribute = self._target.partition(":")
        found: Any = importlib.import_module(module)
        for part in attribute.split("."):
            found = found[int(part)] if part.isdigit() else getattr(found, part)
        while self._additions:
            self._additions[0](found)
            del self._additions[0]
        return found


def lazy(target: str) -> Any:
    """The object *target* (``"package.module:attribute"``), imported when it is used.

    The result stands for a function or a ``typer.Typer``, so it is typed ``Any``.
    A part of the attribute path that is a number indexes a list.
    """
    return Ref(target)


def _resolve(value: Any) -> Any:
    return value.load() if isinstance(value, Ref) else value


def _add_command(
    app: typer.Typer, name: str | None, options: dict[str, Any], function: Any
) -> None:
    app.command(name, **options)(_resolve(function))


class LazyTyper(typer.Typer):
    """A root ``typer.Typer`` whose registrations wait until something reads them."""

    def __init__(self, **settings: Any) -> None:
        #: Registrations not carried out yet, in order: the top-level name and the step.
        self._waiting: list[tuple[str | None, Callable[[typer.Typer], None]]] = []
        self._finish: list[Callable[[typer.Typer], None]] = []
        self._commands: list[CommandInfo] = []
        self._groups: list[TyperInfo] = []
        self._settings = settings
        self._loading = threading.RLock()
        super().__init__(**settings)

    # -- registering --------------------------------------------------------

    def command(self, name: str | None = None, **options: Any) -> Callable[[Any], Any]:
        def register(function: Any) -> Any:
            self._waiting.append(
                (name, lambda app: _add_command(app, name, options, function))
            )
            return function

        return register

    def add_typer(self, typer_instance: Any, **options: Any) -> None:
        self._waiting.append(
            (options.get("name"), lambda app: app.add_typer(_resolve(typer_instance), **options))
        )

    def when_loaded(self, step: Callable[[typer.Typer], None]) -> None:
        """Run *step* on the app each time registrations have been carried out."""
        self._finish.append(step)

    # -- the whole table ----------------------------------------------------

    def _load_all(self) -> None:
        with self._loading:
            if not self._waiting:
                return
            plain = typer.Typer()
            for _name, step in self._waiting:
                step(plain)
            self._commands.extend(plain.registered_commands)
            self._groups.extend(plain.registered_groups)
            self._waiting.clear()
            for finish in self._finish:
                finish(self)

    @property
    def registered_commands(self) -> list[CommandInfo]:
        self._load_all()
        return self._commands

    @registered_commands.setter
    def registered_commands(self, value: list[CommandInfo]) -> None:
        self._commands = value

    @property
    def registered_groups(self) -> list[TyperInfo]:
        self._load_all()
        return self._groups

    @registered_groups.setter
    def registered_groups(self, value: list[TyperInfo]) -> None:
        self._groups = value

    # -- one command --------------------------------------------------------

    def _for_command_line(self, argv: list[str]) -> typer.Typer | None:
        """An app with only what *argv* runs, or ``None`` when it needs the whole table.

        The first word decides: a registered command, or an option that ends the run.
        Anything else (no command, ``--help``, a misspelt name) lists or searches the
        table, and so does shell completion, which names its variable ``_NOVA_COMPLETE``
        after the program.
        """
        if self.registered_callback is None:
            return None  # Typer runs an app of one command without its name
        if not argv or any(n.startswith("_") and n.endswith("_COMPLETE") for n in os.environ):
            return None
        names = {name for name, _step in self._waiting}
        if None in names or (argv[0] not in names and argv[0] not in _ROOT_ONLY):
            return None
        one = typer.Typer(**self._settings)
        one.registered_callback = self.registered_callback
        for name, step in self._waiting:
            if name == argv[0]:
                step(one)
        for finish in self._finish:
            finish(one)
        return one

    def only(self, name: str) -> typer.Typer:
        """An app with just the command *name*, for a process that has the whole table.

        Calling the whole app builds the options of every command first.
        """
        one = typer.Typer(**self._settings)
        one.registered_callback = self.registered_callback
        one.registered_commands = [c for c in self.registered_commands if c.name == name]
        for finish in self._finish:
            finish(one)
        return one

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if not args and not kwargs and (one := self._for_command_line(sys.argv[1:])):
            return one()
        return super().__call__(*args, **kwargs)
