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
"""Which directory a run id names, for every ``nova serve`` route that reads a capsule.

A request names a run, never a location. :func:`resolve_capsule` is the only way from
one to a directory: it takes one safe path segment (or the run id a manifest records),
keeps the result inside the directories the server reads, and refuses a capsule that
holds a link or a special file at its top level.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from pathlib import Path
from typing import Any, TypeVar

from fastapi import HTTPException

from novafabric._capsule_fs import capsule_root_pin_scope, pin_capsule_root
from novafabric._safe_path import is_safe_path_segment
from novafabric.serve.capsule_loader import (
    confined_capsule_root,
    discover_capsule_dirs,
    load_capsule_manifest,
)

__all__ = [
    "ULID_RE",
    "RUN_CHANGED",
    "ContextThreadPoolExecutor",
    "confine_capsule_root",
    "held_identity",
    "held_while_written",
    "hold_capsule",
    "holding_capsules",
    "manifest_limits",
    "manifest_run_ids",
    "refuse_top_level_links",
    "request_bounds",
    "resolve_capsule",
]

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

ULID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")

class TopLevelEntryRefusal(HTTPException):
    """403 for a link or a special file at a capsule's top level, naming the entries."""

    def __init__(self, names: list[str], say: Callable[[str], str]) -> None:
        self._names = names[:20]
        self._say = say
        super().__init__(status_code=403, detail=say(", ".join(self._names)))

    def detail_below_admin(self) -> str:
        """:attr:`detail` for a caller below ``admin``: hidden names are placeholders."""
        from novafabric.serve.hidden_names import HiddenNames  # noqa: PLC0415

        hidden = HiddenNames()
        return self._say(", ".join(hidden.capsule_file(name) for name in self._names))


def refuse_top_level_links(cdir: Path) -> Path:
    """Refuse (403) a capsule whose top level holds a symbolic link or a special file.

    Every ``{run_id}`` route reads well-known top-level files (``capsule.yaml``,
    the JSONL streams, ``redaction-proof.json``) or the ``inputs``/``outputs``
    directories. A link planted there would hand its target to a read-scope
    caller. NovaFabric never writes a link into a capsule, so one at the top
    level means the capsule was tampered with. One ``scandir`` per request keeps
    this cheap; files under ``inputs``/``outputs`` are opened through
    :mod:`novafabric._capsule_fs` by the file route itself.
    """
    try:
        with os.scandir(cdir) as entries:
            linked: list[str] = []
            special: list[str] = []
            for e in entries:
                if e.is_symlink():
                    linked.append(e.name)
                elif not (e.is_file(follow_symlinks=False) or e.is_dir(follow_symlinks=False)):
                    special.append(e.name)  # a FIFO, socket or device: a read would hang
    except OSError as exc:
        raise HTTPException(status_code=404, detail="run not readable") from exc
    if linked:
        linked.sort()
        logger.warning(
            "capsule_symlink_refused", extra={"capsule": str(cdir), "links": linked[:20]}
        )
        raise TopLevelEntryRefusal(
            linked,
            lambda names: (
                f"capsule holds {len(linked)} symlink(s) at its top level "
                f"({names}); nova serve never follows a link in a capsule"
            ),
        )
    if special:
        special.sort()
        logger.warning(
            "capsule_special_file_refused",
            extra={"capsule": str(cdir), "entries": special[:20]},
        )
        raise TopLevelEntryRefusal(
            special,
            lambda names: (
                f"capsule holds {len(special)} special file(s) at its top level "
                f"({names}); a capsule holds only regular files and directories"
            ),
        )
    return cdir


def confine_capsule_root(candidate: Path, capsule_dir: Path) -> Path:
    """Refuse (403) a capsule-dir entry that is a link resolving outside the read roots.

    ``nova serve`` lists only real directories (see
    :func:`novafabric._capsule_fs.iter_capsule_dirs`), but a run can still be
    named directly. An alias inside the capsule dir (``latest -> 01J...``) keeps
    working; a link to a directory elsewhere would put that directory's files
    behind every ``{run_id}`` route, past the confinement every request-supplied
    path gets, so it is refused. The *resolved* path is returned, so changing
    where that link points afterwards changes nothing. It does not hold the
    directory itself in place: that is :func:`hold_capsule`.
    """
    confined = confined_capsule_root(candidate, capsule_dir)
    if confined is None:
        raise HTTPException(
            status_code=403,
            detail=(
                f"run {candidate.name} is a symlink that resolves outside the "
                "directories this server reads; nova serve never follows it"
            ),
        )
    return confined


def _directory_identity(path: Path) -> tuple[int, int] | None:
    """``(st_dev, st_ino)`` of *path* if it is a directory and not a link to one."""
    try:
        found = os.lstat(path)
    except OSError:
        return None
    return (found.st_dev, found.st_ino) if stat.S_ISDIR(found.st_mode) else None


#: What a caller is told when the run it asked for is not the directory it was.
RUN_CHANGED = "Not shown: run changed while reading, retry."

#: The run directories this request resolved, with their ``(st_dev, st_ino)``;
#: ``None`` outside :func:`holding_capsules`.
_request_holds: ContextVar[dict[Path, tuple[int, int]] | None] = ContextVar(
    "novafabric_serve_run_holds", default=None
)


def hold_capsule(cdir: Path) -> Path:
    """Hold the resolved directory *cdir* for the rest of the request; return it.

    From here on every ``novafabric._capsule_fs`` open below *cdir* refuses a
    directory other than this one, and :func:`holding_capsules` reports a name
    that no longer means it. A read on another thread needs this context. Outside
    a request this does nothing.
    """
    holds = _request_holds.get()
    if holds is None:
        return cdir
    identity = _directory_identity(cdir)
    if identity is None:
        raise HTTPException(status_code=409, detail=RUN_CHANGED)
    pin_capsule_root(cdir, holds.setdefault(cdir, identity))  # the first one found
    return cdir


def held_identity(cdir: Path) -> list[int]:
    """``[st_dev, st_ino]`` *cdir* is held by, else of the directory there now.

    For a reader in another process, which pins the directory it is told. ``[0, 0]``,
    which no directory has, when there is none.
    """
    holds = _request_holds.get()
    found = (holds.get(cdir) if holds else None) or _directory_identity(cdir)
    return list(found or (0, 0))


@contextmanager
def holding_capsules() -> Iterator[Callable[[], bool]]:
    """One request's holds; yields whether any run it resolved has changed.

    A directory changed in place (a score, a redaction) is the same directory.
    One that was replaced, removed or made a link is not, and neither is one a
    read was refused for, even if the name means the old directory again.
    """
    holds: dict[Path, tuple[int, int]] = {}
    with capsule_root_pin_scope() as refusals:
        token = _request_holds.set(holds)
        try:
            yield lambda: bool(refusals) or any(
                _directory_identity(cdir) != identity for cdir, identity in list(holds.items())
            )
        finally:
            _request_holds.reset(token)


@contextmanager
def held_while_written(cdir: Path) -> Iterator[None]:
    """Hold *cdir*, one of many a request writes, only while that one is worked on.

    As :func:`hold_capsule`, but the run is not checked again at the end of the
    request: another run of a long scan may be removed without undoing this one's
    answer. A read or write refused for it is still reported.
    """
    identity = _directory_identity(cdir)
    if identity is None:
        raise HTTPException(status_code=409, detail=RUN_CHANGED)
    with capsule_root_pin_scope():
        pin_capsule_root(cdir, identity)
        yield


class ContextThreadPoolExecutor(ThreadPoolExecutor):
    """A pool whose work runs in the context of its submitter, so the holds go with it."""

    def submit(
        self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any
    ) -> Future[_T]:
        return super().submit(copy_context().run, fn, *args, **kwargs)


def resolve_capsule(run_id: str, capsule_dir: Path) -> Path:
    """Find the capsule directory for a run_id; 404 if absent, 403 if linked or out of roots."""
    if not is_safe_path_segment(run_id):
        raise HTTPException(status_code=400, detail="invalid run_id")
    candidate = capsule_dir / run_id
    if candidate.is_symlink() and candidate.is_dir():
        candidate = confine_capsule_root(candidate, capsule_dir)
    if candidate.is_dir() and (candidate / "capsule.yaml").exists():
        return hold_capsule(refuse_top_level_links(candidate))
    if candidate.is_dir() and (candidate / "capsule.yaml").is_symlink():
        return refuse_top_level_links(candidate)  # a dangling linked manifest: 403
    # Fallback: run_id may be the manifest's run_id, not the directory name. Run
    # ids are ULIDs; anything else cannot match, and a miss costs no manifest
    # parse per request (review serve-10).
    found = manifest_run_ids.lookup(run_id, capsule_dir) if ULID_RE.match(run_id) else None
    if found is not None:
        # The index is as old as the store's mtime: a directory swapped for a link
        # since it was built is held to the same roots as one named directly.
        return hold_capsule(refuse_top_level_links(confine_capsule_root(found, capsule_dir)))
    raise HTTPException(status_code=404, detail=f"run not found: {run_id}")


#: The limits of the current request, as ``read_bounds`` gives them, for the
#: manifest lookup of ``resolve_capsule`` (ADR-0339). ``None`` where none apply.
request_bounds: ContextVar[tuple[int, int, int, int, int] | None] = ContextVar(
    "novafabric_serve_request_bounds", default=None
)


def manifest_limits() -> tuple[int, int, int] | None:
    """The value, depth and manifest-size limits of this request, if it has any."""
    bounds = request_bounds.get()
    if bounds is None or all(bound == sys.maxsize for bound in bounds[2:]):
        return None
    return bounds[2], bounds[3], bounds[4]


class _ManifestRunIdIndex:
    """``run_id -> capsule dir`` for the manifest-run-id fallback, rebuilt on change.

    Valid while the store's own mtime is unchanged — capsule directories are
    direct children, so adding or removing one changes it. A directory that had
    no manifest when the index was built (a capture still writing) is rechecked
    on a miss, since writing the manifest inside it does not touch the store.

    Each manifest is held to the request's limits; one over them is left out of
    the index, so its run is found by its directory name only. There is an index
    for each set of limits, as they decide what is in it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_store: dict[
            tuple[Path, tuple[int, int, int] | None], tuple[int, dict[str, Path], set[Path]]
        ] = {}

    def lookup(self, run_id: str, store: Path) -> Path | None:
        try:
            mtime = store.stat().st_mtime_ns
        except OSError:
            return None
        limits = manifest_limits()
        with self._lock:
            cached = self._by_store.get((store, limits))
            if cached is None or cached[0] != mtime:
                cached = (mtime, *self._build(store, limits))
                self._by_store[(store, limits)] = cached
            _, index, pending = cached
            if run_id not in index and pending:
                for d in [d for d in pending if (d / "capsule.yaml").exists()]:
                    pending.discard(d)
                    self._add(index, d, limits)
            return index.get(run_id)

    @staticmethod
    def _add(
        index: dict[str, Path], d: Path, limits: tuple[int, int, int] | None
    ) -> None:
        try:
            if limits is None:
                run_id = load_capsule_manifest(d).get("run_id")
            else:
                from novafabric.diff._engine import (  # noqa: PLC0415
                    ComparisonTooLargeError,
                    ReadLimits,
                    manifest_reader,
                )

                values, depth, size = limits
                read = manifest_reader(
                    ReadLimits(max_values=values, max_depth=depth, max_manifest_bytes=size)
                )
                try:
                    run_id = load_capsule_manifest(d, read).get("run_id")
                except ComparisonTooLargeError as exc:
                    logger.warning(
                        "manifest not indexed by run id: %s is over the %s limit",
                        d.name, exc.measure,
                    )
                    return
        except (FileNotFoundError, ValueError, OSError):
            return
        if isinstance(run_id, str) and run_id not in index:
            index[run_id] = d

    def _build(
        self, store: Path, limits: tuple[int, int, int] | None
    ) -> tuple[dict[str, Path], set[Path]]:
        index: dict[str, Path] = {}
        for d in discover_capsule_dirs(store):
            self._add(index, d, limits)
        try:
            listed = {d for d in store.iterdir() if d.is_dir() and not d.is_symlink()}
        except OSError:
            listed = set()
        pending = {d for d in listed if not (d / "capsule.yaml").exists()}
        return index, pending


manifest_run_ids = _ManifestRunIdIndex()
