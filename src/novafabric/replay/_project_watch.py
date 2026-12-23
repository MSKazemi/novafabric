"""What a sandboxed command changed that a later, unconfined run would load.

The working directory is writable inside ``--hermetic``, and Landlock cannot take
that back for ``.novafabric/``, nor can either backend for a masker module kept
elsewhere in it. Both are read and imported by the next run outside any sandbox,
so they are compared before and after the command.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import stat
import sys
from collections.abc import Sequence
from pathlib import Path


class ProjectWatch:
    """``cwd/.novafabric`` and the files of *modules* under *cwd*, as they are now."""

    def __init__(self, cwd: Path, modules: Sequence[str] = ()) -> None:
        self._cwd = cwd
        self._roots = [cwd / ".novafabric", *_module_files(modules, cwd)]
        self._before = _state(cwd, self._roots, trusted=None)

    def changed(self) -> list[str]:
        """The paths, relative to *cwd*, that were added, removed or changed."""
        after = _state(self._cwd, self._roots, trusted=self._before)
        return sorted(
            rel for rel in self._before.keys() | after.keys()
            if self._before.get(rel) != after.get(rel)
        )


def _module_files(modules: Sequence[str], cwd: Path) -> list[Path]:
    """The source of each imported module and its parent packages, where it is
    under *cwd*, with the bytecode cache Python would load in its place."""
    names = {
        ".".join(parts[: i + 1])
        for parts in (module.split(".") for module in modules)
        for i in range(len(parts))
    }
    found: list[Path] = []
    for name in sorted(names):
        source = getattr(sys.modules.get(name), "__file__", None)
        if not source:
            continue
        path = Path(os.path.abspath(source))
        if not (path.is_relative_to(cwd) or path.resolve().is_relative_to(cwd)):
            continue
        found.append(path)
        if path.suffix == ".py":
            found.append(Path(importlib.util.cache_from_source(str(path))))
    return found


def _state(cwd: Path, roots: Sequence[Path], trusted: dict[str, str] | None) -> dict[str, str]:
    """``relative path -> what is there``, following links.

    A linked directory is entered on the first look (*trusted* is ``None``), and
    afterwards only if it was the same link then: one the command made is named,
    never walked, so it cannot send this process through the whole host.
    """
    state: dict[str, str] = {}
    seen: set[tuple[int, int]] = set()
    pending = list(reversed(roots))
    while pending:
        path = pending.pop()
        rel = os.path.relpath(path, cwd)
        link = ""
        try:
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                link = f"-> {os.readlink(path)} "
                info = os.stat(path)
            if stat.S_ISDIR(info.st_mode):
                state[rel] = f"{link}directory"
                if link and trusted is not None and trusted.get(rel) != state[rel]:
                    continue
                if (info.st_dev, info.st_ino) in seen:  # a link back up the tree
                    continue
                seen.add((info.st_dev, info.st_ino))
                pending.extend(sorted(path.iterdir(), reverse=True))
            elif stat.S_ISREG(info.st_mode):
                state[rel] = link + _digest(path)
            else:  # a FIFO or device: opening it could block
                state[rel] = f"{link}special"
        except (FileNotFoundError, NotADirectoryError):
            if link:
                state[rel] = f"{link}dangling"
        except OSError:
            state[rel] = f"{link}unreadable"
    return state


def _digest(path: Path) -> str:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()
