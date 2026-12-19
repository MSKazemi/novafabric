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
"""A server path as a response shows it: in full to ``admin`` only.

An absolute path tells a caller the server's user name and layout. Any other scope gets
the path relative to the server user's home (``~/...``) or, outside it, its last
component. That form is for display; it is not a path the caller can send back.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Final

from novafabric.serve import authz

__all__ = ["full_paths", "shown_fields", "shown_path", "shown_record", "shown_text"]

#: An absolute path inside free text. A "/" that follows a word character, ".", "~",
#: "}", "-" or "/" is part of a relative path, a route template or a URL instead.
_PATH_IN_TEXT: Final = re.compile(
    r"(?:(?<=file://)|(?<![\w.~/}\-]))/(?!/)[^\s'\"`,;:()\[\]<>|]+"
)
#: This server's own routes, which audit records name and which are not files.
_ROUTE_PREFIXES: Final = ("/api/", "/v0/", "/v1/")


def full_paths(connection: Any) -> bool:
    """True when the request's admitted credential holds ``admin``."""
    held = authz.held_credential(connection)
    return held is not None and held.scope is authz.Scope.admin


def shown_path(path: str | os.PathLike[str], *, full: bool) -> str:
    """*path* as a response shows it. A relative path is returned as it is."""
    text = os.fspath(path)
    if full or not os.path.isabs(text):
        return text
    target = Path(os.path.normpath(text))
    try:
        home = Path.home()
    except RuntimeError:
        return target.name
    # A home of "/" (a service account) would keep every path whole.
    if home != Path(home.anchor) and target.is_relative_to(home):
        relative = target.relative_to(home)
        return "~" if relative == Path(".") else f"~/{relative.as_posix()}"
    return target.name


def shown_text(text: str, root: str | os.PathLike[str], *, full: bool) -> str:
    """*text* (a message or tool output) with *root* written as :func:`shown_path` does."""
    prefix = os.fspath(root)
    if full or prefix == os.path.abspath(os.sep):
        return text
    return text.replace(prefix, shown_path(prefix, full=False))


def shown_fields(body: dict[str, Any], *fields: str, full: bool) -> dict[str, Any]:
    """*body* with the path in each of *fields* shown as :func:`shown_path` does.

    Returns a copy unless *full*, so a cached or shared row keeps its path.
    """
    if full:
        return body
    return {
        key: shown_path(value, full=False) if key in fields and isinstance(value, str) else value
        for key, value in body.items()
    }


def shown_record(value: Any, *, full: bool) -> Any:
    """A JSON record with every absolute path in its strings shown as :func:`shown_path` does.

    For records whose text is free-form (an audit entry's arguments, command and
    error). Returns a copy unless *full*: what is stored is never changed.
    """
    if full:
        return value
    if isinstance(value, dict):
        return {key: shown_record(item, full=False) for key, item in value.items()}
    if isinstance(value, list):
        return [shown_record(item, full=False) for item in value]
    if not isinstance(value, str):
        return value
    # The home goes first and whole, so a space in it does not split the path.
    try:
        home = Path.home()
    except RuntimeError:
        home = None
    if home is not None and home != Path(home.anchor):
        value = value.replace(f"{home}{os.sep}", "~/")
    return _PATH_IN_TEXT.sub(_shown_match, value)


def _shown_match(match: re.Match[str]) -> str:
    path = match.group()
    return path if path.startswith(_ROUTE_PREFIXES) else shown_path(path, full=False)
