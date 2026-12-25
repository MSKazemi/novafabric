# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Keep dynamic text out of Rich markup in CLI output.

Rule: **every dynamic value inside a markup string goes through** :func:`safe`;
static styled labels stay literal::

    err_console.print(f"[red]Error:[/red] {safe(exc)}")      # right
    err_console.print(f"[red]Error:[/red] {exc}")            # wrong

``Console.print``, ``.log`` and ``.rule`` parse their text as Rich markup. A value
that is pasted into that text unescaped is parsed too, so text the user, a capsule
or an exception supplies can:

* crash the command: a value containing ``[/x]`` raises
  :class:`rich.errors.MarkupError`, and the user sees a traceback instead of the
  message;
* change what the reader sees: ``[conceal]``, ``[link=...]`` or a style tag inside a
  path, run id or error message hides text, adds a link or restyles the line.

A dynamic value is anything not written literally in the source: exception
messages, paths, run and capsule ids, field values read from a capsule or a file,
user arguments. Numbers formatted with a numeric spec (``{n:,}``, ``{x:.2f}``),
``len(...)`` and comparisons cannot carry markup and need no wrapping.

Two other ways out exist when a whole string is dynamic: pass ``markup=False`` to
the call, or print a :class:`rich.text.Text`. Neither is needed when every value
goes through :func:`safe`.

``tests/cli/test_cli_markup_guard.py`` enforces the rule with an AST scan of
``src/novafabric/cli/`` and a ratcheting baseline of the call sites that predate
it (``tests/cli/cli_markup_baseline.txt``): new code must not add to it.

Use :func:`safe`, not :func:`rich.markup.escape`: ``escape`` leaves ESC and other
control characters in place. A value printed without markup (``markup=False``,
``typer.echo``, a :class:`rich.text.Text`) goes through
:func:`novafabric._oneline.printable` instead.

**Emoji codes.** Rich also replaces ``:name:`` in the text, with ``markup=False`` too,
and has no escape for it: a stored ``agent:x:bot`` is shown as another value. So every
console is built with ``Console(emoji=False, ...)``. A ``Panel`` title does not follow
its console; pass :func:`literal` for a title that is not a constant.
``tests/cli/test_console_prints_emoji_codes_literally.py`` enforces both.
"""

from __future__ import annotations

from rich.markup import escape
from rich.text import Text

from novafabric._oneline import printable

__all__ = ["literal", "safe"]


def literal(value: object) -> Text:
    """Return *value* as a :class:`rich.text.Text`: no markup and no emoji code is read."""
    return Text(printable(value))


def safe(value: object) -> str:
    """Return *value* as text that Rich prints literally inside a markup string.

    ``str(value)`` with every ``[`` that could open a markup tag escaped, so the text
    renders as given and never raises :class:`rich.errors.MarkupError`. Control
    characters other than newline and tab are shown as escapes (:func:`printable`),
    so the text cannot send sequences to the terminal.
    """
    return escape(printable(value))
