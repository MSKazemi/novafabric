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
"""Whether ``opa test`` has anything to run in a bundle: it exits 0 when it has not."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final

#: A statement that starts a test rule (``test_x``, ``todo_test_x``, ``a.test_x``).
#: Deliberately loose: a false match only lets ``opa`` run, as it did before.
_TEST_RULE: Final = re.compile(
    r"(?:^|[;{}])[ \t]*(?:default[ \t]+)?(?:[A-Za-z_]\w*\.)*(?:todo_)?test_\w", re.MULTILINE
)


def _rego_files(root: Path) -> Iterator[Path]:
    """The ``.rego`` files under *root*, those behind a directory link included.

    ``Path.rglob`` does not go into one, and refusing a bundle whose tests sit
    there is worse than letting ``opa`` look. Each real directory is read once.
    """
    seen: set[str] = set()
    for folder, subfolders, names in os.walk(root, followlinks=True):
        real = os.path.realpath(folder)
        if real in seen:
            subfolders.clear()  # a link back into the tree
            continue
        seen.add(real)
        for name in names:
            path = Path(folder, name)
            if name.endswith(".rego") and path.is_file():
                yield path


def nothing_to_test(bundle: str) -> str | None:
    """Why ``opa test`` on *bundle* would pass without running a test, else ``None``.

    ``None`` also for what cannot be looked at: ``opa`` names that problem itself.
    """
    root = Path(bundle)
    try:
        if root.is_dir():
            files = list(_rego_files(root))
            if not files:
                return "no .rego file"
        elif root.is_file() and root.suffix == ".rego":
            files = [root]
        else:
            return None
        for path in files:
            if _TEST_RULE.search(path.read_text(encoding="utf-8", errors="replace")):
                return None
    except OSError:
        return None
    return "no test_ rule"
