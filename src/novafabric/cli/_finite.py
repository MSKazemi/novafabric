"""Refuse ``nan`` and an infinity for every decimal option of every command.

``float("nan")`` is a float, and a ``min=`` does not stop it: every comparison with it
is false, so a threshold or deadline of ``nan`` is a check that never fails. ``inf`` is
no limit at all. The rule is applied to the whole command tree, like the output guard,
so a new option has it without asking.
"""

from __future__ import annotations

import functools
import math
from typing import Any

import typer


def _guard_command(command: Any) -> None:
    original = command.callback
    annotations = getattr(original, "__annotations__", {})
    if original is None or not any("float" in str(a) for a in annotations.values()):
        return
    flags = {param.name: max(param.opts, key=len) for param in command.params if param.opts}

    @functools.wraps(original)
    def guarded(*args: Any, **kwargs: Any) -> Any:
        for name, value in kwargs.items():
            if isinstance(value, float) and not math.isfinite(value):
                raise typer.BadParameter(
                    f"must be a finite number, got {value}",
                    param_hint=f"'{flags.get(name, name)}'",
                )
        return original(*args, **kwargs)

    command.callback = guarded


def guard_decimal_options(command: Any) -> None:
    """Guard the decimal options of *command* and of every command under it."""
    _guard_command(command)
    for child in getattr(command, "commands", {}).values():
        guard_decimal_options(child)
