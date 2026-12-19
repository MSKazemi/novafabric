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
from pathlib import Path
from typing import Any

from novafabric.serve import authz

__all__ = ["full_paths", "shown_path", "shown_text"]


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
