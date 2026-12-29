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
"""The one legal-hold store (ADR-0031 §3/§4, ADR-0134 D4, ADR-0206 D2).

Every writer and every deletion reader goes through this module:

* **writers** — ``nova hold create|release`` and ``POST /api/holds[/{id}/release]``;
* **readers** — ``nova retention plan|apply|status|explain``, ``nova capsule delete``,
  ``nova export-retention``, the governed server/serve delete paths
  (:func:`novafabric.server.capsule_delete.active_hold_ids`, which also backs
  ``metadata_store.run_delete`` and the evidence cart), and ``GET /api/holds``.

**Where holds live.** New holds are written to exactly one place,
:func:`novafabric._paths.legal_holds_root` — ``$NOVAFABRIC_HOME/registries/<registry>/
holds.jsonl``. Before this module the CLI wrote ``./.novafabric/registries`` under the
shell's working directory and the API wrote ``<capsule_dir>/../registries``, and each
deletion path read only one of them, so a hold placed on one surface did not stop
deletion on the other.

**Holds already on disk stay honoured.** Readers consult, in order and de-duplicated:
the canonical root, the legacy CLI root (``./.novafabric/registries`` under the
current working directory) and any root the caller knows about (the serve/server
capsule base's ``<capsule_dir>/../registries``). ``release`` finds a hold in any of
them. Nothing is moved: a hold file is legal evidence and is never rewritten except to
stamp ``released_at``.

**Deletes and placements take turns.** Each delete or purge of a capsule holds
:func:`deletion_guard` (shared) from its last read of the holds until the capsule is
gone, and :func:`place_hold` takes the same lock exclusively. So do a crypto-shred,
``nova pii dek-rows remove``,
``nova redact`` (CLI and ``nova serve``), ``nova migrate-schema``,
``nova doctor --recover``, the writers of ``capsule.yaml``, the revocation of a
key encryption key and the key replay of ``nova restore`` (one key at a time), from their
last read of the holds until their last change. A
placement locks the registries of its own ``NOVAFABRIC_HOME``; a delete locks every
location it reads holds from, because another process's home can be one of them. So a hold that was
reported as placed there is seen by every delete that has not finished, and a placement
made while one runs returns only after it. Not locked: a location that does not exist
and that the delete may not make (:func:`deletion_guard`). A lock that cannot be taken
raises :class:`HoldLockError`, which names the file and what to change.

**Fail closed.** A ledger line that cannot be parsed, or a ledger that cannot be read,
is reported as an active hold with id ``__corrupt__:<registry>`` — "we could not read
it" never reads as "there is no hold".

Record format (one JSON object per line, unchanged)::

    {"hold_id": str, "registry": str, "reason": str, "duration_days": int | null,
     "created_at": str, "released_at": str | null}
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import stat
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from novafabric import _paths
from novafabric._lines import cut_text, split_lines
from novafabric._safe_path import atomic_write_bytes
from novafabric._stored_record import StoredRecordError
from novafabric.capture._line_append import append_line
from novafabric.capture.key_notice import Warn, credential_warning, log_warning

logger = logging.getLogger(__name__)

HOLDS_FILENAME = "holds.jsonl"
_LOCK_FILENAME = ".holds.lock"
CORRUPT_HOLD_PREFIX = "__corrupt__:"
#: Lock files directly in a hold root, shared with whoever shares its ledgers.
#: A delete holds the first from its last look at the holds until the capsule is gone.
#: Everyone passes the second to take the first, so that a hold placement which waits
#: is not overtaken by a stream of new deletes.
_DELETE_LOCK_FILENAME = ".delete.lock"
_DELETE_GATE_FILENAME = ".delete-gate.lock"
DELETE_LOCK_FILENAMES = (_DELETE_LOCK_FILENAME, _DELETE_GATE_FILENAME)
#: A location that cannot take a lock file for one of these cannot take a ledger either.
_CANNOT_CREATE = frozenset(
    {errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOSPC}
)
_MAX_REGISTRY_LEN = 255


class HoldStoreError(Exception):
    """Base class for legal-hold store failures."""


class InvalidRegistryNameError(HoldStoreError, ValueError):
    """The registry name is empty or could escape the hold store directory."""


class HoldNotFoundError(HoldStoreError, LookupError):
    """No active hold with this id exists in any hold location."""


class HoldLockError(OSError):
    """A hold lock cannot be taken. Names the file and the remedy.

    Removing a lock file is never the remedy: whoever has it open would no longer
    exclude whoever opens the new one.
    """


_NO_ACCESS = (
    "give this user read and write access to it and its directory, or have their owner do so"
)
_NO_LOCKS = "check that the filesystem's lock service runs and that it is mounted with locking"
_NO_ROOM = "free space or raise the quota on that filesystem"
_LOCK_REMEDIES = {
    errno.EACCES: _NO_ACCESS,
    errno.EPERM: _NO_ACCESS,
    errno.EBADF: "over NFS an exclusive lock needs write access to the file: give this user that",
    errno.ENOLCK: _NO_LOCKS,
    errno.ENOSYS: _NO_LOCKS,
    errno.EOPNOTSUPP: _NO_LOCKS,
    errno.ENOSPC: _NO_ROOM,
    errno.EDQUOT: _NO_ROOM,
    errno.EROFS: "that filesystem is read-only: mount it for writing",
}


def _lock_refused(exc: OSError, path: Path) -> HoldLockError:
    """*exc*, met while locking *path*, as the error that says what to change."""
    remedy = _LOCK_REMEDIES.get(
        exc.errno or 0, "check what is at that path: it must be one this user can open"
    )
    return HoldLockError(
        exc.errno, f"the legal holds cannot be locked ({exc.strerror}); {remedy}", str(path)
    )


@dataclass(frozen=True)
class HoldRecord:
    """One legal hold as read from a ledger, plus the file it came from."""

    hold_id: str
    registry: str
    reason: str
    duration_days: int | None
    created_at: str
    released_at: str | None
    source: Path

    @property
    def active(self) -> bool:
        return self.released_at is None

    @property
    def corrupt(self) -> bool:
        return self.hold_id.startswith(CORRUPT_HOLD_PREFIX)

    def as_dict(self) -> dict[str, Any]:
        """The stored/API shape (``source`` is local bookkeeping, not part of it)."""
        return {
            "hold_id": self.hold_id,
            "registry": self.registry,
            "reason": self.reason,
            "duration_days": self.duration_days,
            "created_at": self.created_at,
            "released_at": self.released_at,
        }


# ---------------------------------------------------------------------------
# Locations
# ---------------------------------------------------------------------------


def canonical_holds_root() -> Path:
    """Where every new hold is written (``$NOVAFABRIC_HOME/registries``)."""
    return _paths.legal_holds_root()


def legacy_cli_holds_root() -> Path:
    """Where ``nova hold`` wrote before unification: ``./.novafabric/registries``.

    Stays relative when there is no working directory to name, and then
    :func:`location_problem` reports it.
    """
    relative = Path(".novafabric") / "registries"
    try:
        return Path.cwd() / relative
    except OSError:
        return relative


def _working_directory_known() -> bool:
    try:
        os.getcwd()
    except OSError:
        return False
    return True


def _unlocatable(path: Path) -> bool:
    """True when *path* is relative to a working directory that is gone."""
    return not path.is_absolute() and not _working_directory_known()


def capsule_base_holds_roots(capsule_dir: Path) -> tuple[Path, ...]:
    """Where ``POST /api/holds`` wrote before unification: beside the capsule store.

    A store can be spelled so that "beside" means different directories (``.``,
    ``..`` after a link), and a protection missed lets a delete through, so
    every reading is searched: as written, as text, and as the filesystem
    resolves it. Capsules live inside the store and must never act as a hold, so
    nothing inside it is searched, with two exceptions that only ever refuse: a
    store link whose storage is away, and a store written as ``.``, for which
    "beside" as written is the store itself.
    """
    stores = [capsule_dir]
    try:
        stores.append(Path(os.path.abspath(capsule_dir)))
        stores.append(capsule_dir.resolve())
    except (OSError, RuntimeError):  # a link loop, or no working directory
        pass
    roots = [store.parent / "registries" for store in stores]
    if unresolved_link_on_path(capsule_dir) is not None:
        roots.append(capsule_dir / "registries")  # reads as unresolved
    return tuple(dict.fromkeys(roots))


def hold_roots(extra_roots: Iterable[Path] = ()) -> list[Path]:
    """Every location a hold may live in: canonical first, then legacy, de-duplicated."""
    roots: list[Path] = []
    seen: set[Path] = set()
    for root in (canonical_holds_root(), legacy_cli_holds_root(), *extra_roots):
        try:
            key = root.resolve()
        except (OSError, RuntimeError):  # a link loop: kept, and read as unresolved
            key = root if _unlocatable(root) else Path(os.path.abspath(root))
        if key not in seen:
            seen.add(key)
            roots.append(root)
    return roots


RETENTION_POLICY_FILENAME = "retention-policy.yaml"
WORM_DB_FILENAME = "worm.db"

LOST_LOCATION_REASON = (
    "was there earlier in this process and is gone (storage unmounted?); "
    "if it was removed on purpose, start the command or server again"
)


class HoldLocations:
    """The hold roots of some capsule stores, for a server or sweep that keeps running.

    Pass it as *extra_roots*. Every use iterates it, and every iteration works the
    roots out again (:func:`capsule_base_holds_roots`), so a store link that moves
    or whose storage goes away is seen. It also remembers the ledgers, registries
    and stores it has seen: storage mounted without a link leaves nothing behind
    when it goes, so only the memory tells "gone" from "never there". The readers
    report what is :meth:`lost` as unreadable, which refuses a deletion.
    """

    def __init__(self, *stores: Path, roots: Iterable[Path] = ()) -> None:
        self._lock = threading.Lock()  # a server reads from several threads
        self._stores = list(dict.fromkeys(stores))
        self._searched_only: set[Path] = set()  # not demanded while never seen
        self._roots = tuple(roots)
        self._seen_roots: dict[Path, None] = {}
        self._seen: dict[Path, str] = {}  # what must still be there -> its registry
        tuple(self)  # the first look: what is lost before the first use counts too

    def add_store(self, store: Path, *, required: bool = True) -> None:
        """Search beside *store* as well, from now on.

        A store added with ``required=False`` is left out of :meth:`stores`, and a later
        call does not promote it. Once seen, it is remembered like any other.
        """
        with self._lock:
            if store not in self._stores:
                self._stores.append(store)
                if not required:
                    self._searched_only.add(store)

    def stores(self) -> list[Path]:
        """The capsule stores that are searched beside and must be there."""
        with self._lock:
            return [store for store in self._stores if store not in self._searched_only]

    def __iter__(self) -> Iterator[Path]:
        with self._lock:
            roots = list(self._roots)
            for store in self._stores:
                roots.extend(capsule_base_holds_roots(store))
                # Not ``store.is_dir()``: Python 3.12 raises when it cannot be examined.
                if os.path.isdir(store) and not _unlocatable(store):
                    self._seen[store.absolute()] = "*"
            for root in hold_roots(roots):
                self._remember(root)
            return iter(dict.fromkeys([*roots, *self._seen_roots]))

    def _remember(self, root: Path) -> None:
        if _unlocatable(root):  # nothing to remember it by; readers refuse it
            return
        try:
            names = sorted(os.listdir(root))  # a refusal names the first one lost
        except OSError:  # absent, or unreadable: the readers judge which
            return
        for name in names:
            # Not resolved: the path must keep failing when a link on it breaks.
            reg_dir = root.absolute() / name
            ledger = reg_dir / HOLDS_FILENAME
            if os.path.lexists(ledger):
                # Nothing deletes a ledger, so the file itself must stay.
                self._seen[ledger] = name
            elif not any(
                os.path.lexists(reg_dir / other)
                for other in (WORM_DB_FILENAME, RETENTION_POLICY_FILENAME)
            ):
                continue
            # A policy may be withdrawn, so only its registry directory must stay.
            self._seen[reg_dir] = name
            self._seen_roots[root.absolute()] = None

    def lost(self) -> list[tuple[str, Path]]:
        """``(registry, path)`` of everything seen before that is no longer there."""
        with self._lock:
            seen = list(self._seen.items())
        return [(registry, path) for path, registry in seen if not _ledger_entry(path)]


def refuse_lost_location(extra_roots: Iterable[Path]) -> None:
    """Raise if *extra_roots* remembers a location that is gone (:class:`HoldLocations`).

    Call it after the locations were enumerated, so that nothing lost while they
    were read is taken for absent.

    Raises:
        RegistryStateUnreadableError: naming the first location that is gone.
    """
    if isinstance(extra_roots, HoldLocations):
        for _, path in extra_roots.lost():
            raise RegistryStateUnreadableError(path, LOST_LOCATION_REASON)


def canonical_registry_file(registry: str, filename: str) -> Path:
    """Where a per-registry file belongs: ``$NOVAFABRIC_HOME/registries/<r>/<filename>``.

    The path a new file is written to. It is not created here.
    """
    return canonical_holds_root() / validate_registry_name(registry) / filename


def registry_file_paths(
    registry: str, filename: str, *, extra_roots: Iterable[Path] = ()
) -> list[Path]:
    """Every existing ``<root>/<registry>/<filename>``, canonical first.

    Resolved like holds (:func:`hold_roots`): ``$NOVAFABRIC_HOME/registries/<r>/``,
    then the legacy ``./.novafabric/registries/<r>/`` under the working directory,
    then any caller-known root.
    """
    validate_registry_name(registry)
    return [
        path
        for root in hold_roots(extra_roots)
        if (path := root / registry / filename).is_file()
    ]


def warn_legacy_registry_file(path: Path, canonical: Path, *, used: bool) -> None:
    """Log that a per-registry file outside ``$NOVAFABRIC_HOME/registries`` was found.

    *used* says whether the caller reads it (no canonical copy, or a fail-closed
    gate that consults every copy) or ignores it because the canonical copy wins.
    """
    logger.warning(
        "%s: legacy per-registry file %s, %s; move it to %s",
        path.name,
        path,
        "read" if used else "ignored because the canonical copy takes precedence",
        canonical,
        extra={"legacy_path": str(path), "canonical_path": str(canonical), "used": used},
    )


def preferred_registry_file(registry: str, filename: str) -> Path:
    """The one copy of a per-registry file to read, or where a new one belongs.

    The canonical copy when it exists; otherwise the legacy working-directory copy
    when that exists (logged as a warning); otherwise the canonical path. A legacy
    copy shadowed by a canonical one is logged too, so a stale file is never
    silently ignored. Fail-closed gates that must honour *every* copy use
    :func:`registry_file_paths` instead.
    """
    canonical = canonical_registry_file(registry, filename)
    found = registry_file_paths(registry, filename)
    if not found:
        return canonical
    chosen = found[0]
    for path in found:
        if path != canonical:
            warn_legacy_registry_file(path, canonical, used=path == chosen)
    return chosen


class RegistryStateUnreadableError(HoldStoreError):
    """A per-registry location exists but cannot be inspected (fail closed)."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


def entry_present(path: Path) -> bool:
    """True when a directory entry exists at *path*, whatever it is.

    A regular file, a directory, a special file and a dangling symbolic link all
    count: each is configured state that a deletion gate must read, not skip.
    ``Path.exists``/``is_file`` answer ``False`` for a dangling link and, since
    Python 3.14, for any ``OSError`` (a registry directory without search
    permission included), so they cannot tell "absent" from "cannot tell".

    Raises:
        RegistryStateUnreadableError: the entry cannot be examined (for example
            permission denied on the directory holding it).
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise RegistryStateUnreadableError(path, f"cannot be examined: {exc}") from exc
    return True


def link_does_not_resolve(path: Path) -> bool:
    """True when *path* is a symbolic link whose target cannot be reached.

    A registry directory (or a hold root) kept on other storage behind a link, with
    that storage unmounted, is such a link. ``Path.is_dir`` answers ``False`` for it
    and every path through it raises ``FileNotFoundError``, which the enumerators
    read as "no registry": its holds, WORM locks and policies would vanish. A
    target that cannot be examined (a loop, permission denied) counts too.
    """
    try:
        if not os.path.islink(path):
            return False
        os.stat(path)
    except OSError:
        return True
    return False


UNRESOLVED_LINK_REASON = "is a link that does not resolve (storage unmounted or moved?)"


def unresolved_link_on_path(path: Path) -> Path | None:
    """The link that keeps *path* from existing, or ``None`` when nothing does.

    Walks up from *path* to the nearest entry that exists. If that entry is a link
    that does not resolve (``$NOVAFABRIC_HOME`` on an unmounted share, a
    ``registries`` link, a registry directory link), it is returned: *path* is
    missing only because that storage is unreachable, which is not "no registry".
    An entry that cannot be examined is returned too (fail closed).
    """
    for candidate in (path, *path.parents):
        try:
            os.lstat(candidate)
        except FileNotFoundError:
            continue
        except OSError:
            return candidate
        return candidate if link_does_not_resolve(candidate) else None
    return None


NO_WORKING_DIRECTORY_REASON = (
    "cannot be located: the working directory is gone (deleted or replaced?); "
    "start the command or server again in a directory that exists"
)


def location_problem(path: Path) -> tuple[Path, str] | None:
    """``(path, reason)`` when the hold location *path* cannot be reached, else None.

    A location that is absent holds nothing; one that cannot be reached is not
    taken for absent.
    """
    if _unlocatable(path):
        return path, NO_WORKING_DIRECTORY_REASON
    broken = unresolved_link_on_path(path)
    return None if broken is None else (broken, UNRESOLVED_LINK_REASON)


def _refuse_unresolved(root: Path, registry: str) -> None:
    problem = location_problem(root / registry)
    if problem is not None:
        raise RegistryStateUnreadableError(*problem)


def registry_file_entries(
    registry: str, filename: str, *, extra_roots: Iterable[Path] = ()
) -> list[Path]:
    """Every ``<root>/<registry>/<filename>`` entry present on disk, canonical first.

    Like :func:`registry_file_paths`, but for fail-closed gates: an entry that is
    not a readable regular file (a dangling link, a directory, an unreadable file)
    is returned too, so that reading it fails and the gate refuses.

    Raises:
        RegistryStateUnreadableError: see :func:`entry_present`; also when a root
            or the registry directory is a link that does not resolve, or something
            *extra_roots* remembers (:class:`HoldLocations`) is gone.
    """
    validate_registry_name(registry)
    found: list[Path] = []
    for root in hold_roots(extra_roots):
        _refuse_unresolved(root, registry)
        if entry_present(path := root / registry / filename):
            found.append(path)
    refuse_lost_location(extra_roots)
    return found


def retention_policy_paths(
    registry: str, *, extra_roots: Iterable[Path] = ()
) -> list[Path]:
    """Every ``retention-policy.yaml`` entry for *registry*, canonical first.

    Resolved by :func:`registry_file_entries`. A deletion gate must apply **every**
    file found, so the stricter one wins and a stale legacy policy is never
    silently ignored; an entry that cannot be read must refuse, not be skipped.

    Raises:
        RegistryStateUnreadableError: see :func:`entry_present`.
    """
    return registry_file_entries(registry, RETENTION_POLICY_FILENAME, extra_roots=extra_roots)


def validate_registry_name(registry: str) -> str:
    """Return *registry* if it names exactly one directory inside a hold root.

    Raises:
        InvalidRegistryNameError: empty/blank, too long, a path separator, NUL, or
            a ``.``/``..`` component.
    """
    if not registry or not registry.strip():
        raise InvalidRegistryNameError("registry must not be empty")
    if (
        len(registry) > _MAX_REGISTRY_LEN
        or registry != registry.strip()
        or any(ch in registry for ch in ("/", "\\", "\x00"))
        or ".." in registry
        or registry == "."
    ):
        raise InvalidRegistryNameError(
            f"invalid registry name {registry!r}: must be one path component "
            "without '/', '\\', '..' or surrounding whitespace"
        )
    return registry


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


#: The longest reason that ``POST /api/holds`` takes and that a list shows whole.
MAX_REASON_CHARS = 4_000


def _corrupt(registry: str, path: Path, why: str) -> HoldRecord:
    logger.warning(
        "legal-hold ledger %s: %s — treated as an active hold (fail closed)", path, why
    )
    return HoldRecord(
        hold_id=f"{CORRUPT_HOLD_PREFIX}{registry}",
        registry=registry,
        reason=f"unreadable legal-hold ledger entry in {path}: {why}",
        duration_days=None,
        created_at="",
        released_at=None,
        source=path,
    )


def _encodable(text: str) -> str:
    """*text* with a lone surrogate, which JSON can spell and UTF-8 cannot, as ``\\ud800``."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _parse_line(line: str, registry: str, path: Path) -> HoldRecord:
    try:
        raw = json.loads(line)
        if not isinstance(raw, dict):
            raise TypeError("not a JSON object")
        hold_id = raw["hold_id"]
        if not isinstance(hold_id, str) or not hold_id:
            raise TypeError("hold_id is not a non-empty string")
        duration = raw.get("duration_days")
        released = raw.get("released_at")
        return HoldRecord(
            hold_id=_encodable(hold_id),
            registry=registry,
            reason=_encodable(str(raw.get("reason", ""))),
            duration_days=duration if isinstance(duration, int) else None,
            created_at=_encodable(str(raw.get("created_at", ""))),
            released_at=None if released is None else _encodable(str(released)),
            source=path,
        )
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        return _corrupt(registry, path, f"{type(exc).__name__}: {exc}")


def _unchecked() -> None:
    return None


def read_ledger(
    path: Path, registry: str, check: Callable[[], None] = _unchecked
) -> list[HoldRecord]:
    """Every record in one ``holds.jsonl`` (active and released), fail-closed on damage."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [_corrupt(registry, path, f"unreadable: {exc}")]
    records = []
    for line in split_lines(text):
        check()
        if line.strip():
            records.append(_parse_line(line, registry, path))
    return records


def _read_ledger_cut(path: Path, registry: str) -> Iterator[HoldRecord]:
    """:func:`read_ledger` a line at a time, with each reason cut to ``MAX_REASON_CHARS``."""
    try:
        with path.open(encoding="utf-8") as lines:  # the line ends of split_lines
            for line in lines:
                if line.strip():
                    record = _parse_line(line, registry, path)
                    yield replace(record, reason=cut_text(record.reason, MAX_REASON_CHARS))
    except (OSError, UnicodeDecodeError) as exc:
        yield _corrupt(registry, path, f"unreadable: {exc}")


def _readable_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _ledger_entry(path: Path) -> bool:
    """True unless *path* is certainly absent; "cannot tell" counts as present.

    ``Path.is_file`` raises ``PermissionError`` on Python 3.12 and answers ``False``
    on 3.14 when the registry directory cannot be searched, so it either crashes
    the gate or hides the ledger. :func:`read_ledger` turns an entry it cannot
    read into an active hold, which is the fail-closed answer on both.
    """
    try:
        return entry_present(path)
    except RegistryStateUnreadableError:
        return True


def _ledgers(
    registry: str | None, extra_roots: Iterable[Path]
) -> Iterator[tuple[str, Path, str | None]]:
    """``(registry, ledger, error)`` for every hold ledger; *error* if unlistable."""
    for root in hold_roots(extra_roots):
        problem = location_problem(root if registry is None else root / registry)
        if problem is not None:
            path, reason = problem
            yield registry or "*", path, f"{path} {reason}"
            continue
        if registry is not None:
            path = root / registry / HOLDS_FILENAME
            if _ledger_entry(path):
                yield registry, path, None
            continue
        try:
            if not root.is_dir():
                continue
            reg_dirs = sorted(root.iterdir())
        except OSError as exc:
            yield "*", root, f"hold location cannot be listed: {exc}"
            continue
        for reg_dir in reg_dirs:
            if link_does_not_resolve(reg_dir):
                yield reg_dir.name, reg_dir, f"{reg_dir} {UNRESOLVED_LINK_REASON}"
                continue
            path = reg_dir / HOLDS_FILENAME
            # Not ``reg_dir.is_dir()`` first: since Python 3.14 it answers False
            # when the entry cannot be examined, which would skip the registry.
            if _ledger_entry(path):
                yield reg_dir.name, path, None
    if isinstance(extra_roots, HoldLocations):
        # Last, so that what went away during this listing counts. Whatever
        # *registry* is: a hold there may cover it, and nobody can look.
        for name, path in extra_roots.lost():
            yield name, path, f"{path} {LOST_LOCATION_REASON}"


class LedgersTooLargeError(HoldStoreError):
    """The hold ledgers are over the size limit of the caller."""


def read_holds_cut(most_bytes: int, extra_roots: Iterable[Path] = ()) -> list[HoldRecord]:
    """:func:`read_holds` with long reasons cut, for a list; never for a deletion gate.

    Raises:
        LedgersTooLargeError: the records are over *most_bytes*, their reasons cut.
    """
    merged: dict[tuple[str, str], HoldRecord] = {}
    size = 0
    for reg, path, error in _ledgers(None, extra_roots):
        for record in [_corrupt(reg, path, error)] if error else _read_ledger_cut(path, reg):
            size += len(json.dumps(record.as_dict()))
            if size > most_bytes:
                raise LedgersTooLargeError(f"over {most_bytes} bytes")
            _merge(merged, reg, record)
    return list(merged.values())


def _merge(merged: dict[tuple[str, str], HoldRecord], reg: str, record: HoldRecord) -> None:
    key = (reg, record.hold_id)
    previous = merged.get(key)
    if previous is None or (record.active and not previous.active):
        merged[key] = record


def read_holds(
    registry: str | None = None,
    *,
    extra_roots: Iterable[Path] = (),
    check: Callable[[], None] = _unchecked,
) -> list[HoldRecord]:
    """All hold records (active and released) across every hold location.

    *registry* ``None`` means every registry. A hold id seen in several files is
    reported once, and as active if **any** copy is still active.
    """
    if registry is not None:
        validate_registry_name(registry)
    merged: dict[tuple[str, str], HoldRecord] = {}
    for reg, path, error in _ledgers(registry, extra_roots):
        records = [_corrupt(reg, path, error)] if error else read_ledger(path, reg, check)
        for record in records:
            _merge(merged, reg, record)
    return list(merged.values())


def active_holds(
    registry: str | None = None,
    *,
    extra_roots: Iterable[Path] = (),
    check: Callable[[], None] = _unchecked,
) -> list[HoldRecord]:
    """Unreleased holds (corrupt entries included, fail closed)."""
    records = read_holds(registry, extra_roots=extra_roots, check=check)
    return [h for h in records if h.active]


def active_hold_ids(
    registry: str | None = None,
    *,
    extra_roots: Iterable[Path] = (),
    check: Callable[[], None] = _unchecked,
) -> list[str]:
    """Ids of :func:`active_holds` — what every deletion gate consults."""
    return [h.hold_id for h in active_holds(registry, extra_roots=extra_roots, check=check)]


# ---------------------------------------------------------------------------
# Carrying holds over (a restore that replaces a linked capsule store)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HoldsToCarry:
    """What must move out of hold locations that are about to stop being searched."""

    #: registry -> ledger lines that read as an active hold, verbatim.
    lines: dict[str, list[str]]
    #: Ledgers, registries or roots that exist (or may) and could not be read.
    unread: tuple[str, ...]


def read_holds_to_carry(roots: Iterable[Path]) -> HoldsToCarry:
    """The active holds under *roots*, and what under them could not be read.

    A line that cannot be parsed reads as an active hold, so it is carried too.
    """
    lines: dict[str, list[str]] = {}
    unread: list[str] = []
    for root in dict.fromkeys(roots):
        problem = location_problem(root)
        if problem is not None:
            unread.append(str(problem[0]))
            continue
        try:
            reg_dirs = sorted(root.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            unread.append(str(root))
            continue
        for reg_dir in reg_dirs:
            if link_does_not_resolve(reg_dir):
                unread.append(str(reg_dir))
                continue
            path = reg_dir / HOLDS_FILENAME
            if not _ledger_entry(path):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                unread.append(str(path))
                continue
            found = [
                line
                for line in split_lines(text)
                if line.strip() and _parse_line(line, reg_dir.name, path).active
            ]
            if found:
                lines.setdefault(reg_dir.name, []).extend(found)
    return HoldsToCarry(lines=lines, unread=tuple(dict.fromkeys(unread)))


def unread_holds_line(hold_id: str, registry: str, locations: Iterable[str]) -> str:
    """A ledger line for a hold that stands in for locations nobody could read."""
    return json.dumps(
        {
            "hold_id": hold_id,
            "registry": registry,
            "reason": (
                "a restore replaced the capsule store link and could not read the legal "
                f"holds at {', '.join(locations)}; check the holds and WORM locks there, "
                "then release this hold"
            ),
            "duration_days": None,
            "created_at": datetime.now(tz=timezone.utc).isoformat(),
            "released_at": None,
        }
    )


def carry_holds(into_root: Path, lines: dict[str, list[str]]) -> None:
    """Append each line to ``<into_root>/<registry>/holds.jsonl`` unless it is there.

    Safe to repeat: a line already present, or whose hold is already active in
    that ledger, is not written again.
    """
    for registry, wanted in lines.items():
        path = into_root / registry / HOLDS_FILENAME
        with _ledger_lock(path.parent):
            records = read_ledger(path, registry) if _ledger_entry(path) else []
            # An existing ledger that cannot be opened raises: nothing is appended blind.
            present = (
                set(split_lines(path.read_bytes().decode("utf-8", "replace")))
                if records
                else set()
            )
            active = {r.hold_id for r in records if r.active and not r.corrupt}
            missing = [
                line
                for line in wanted
                if line not in present
                and _parse_line(line, registry, path).hold_id not in active
            ]
            if not missing:
                continue
            with path.open("a+b") as f:
                for line in missing:
                    append_line(f, (line + "\n").encode("utf-8"), name=path.name)
                os.fsync(f.fileno())


@dataclass(frozen=True)
class LedgerMerge:
    """What :func:`merge_ledger` did with the holds of an older copy of a ledger."""

    #: Holds that are active in the live ledger because of the merge.
    added: tuple[str, ...] = ()
    #: Active in the copy, released here after the copy was made: they stay released.
    released_since: tuple[str, ...] = ()
    #: Released in the copy, active here: they stay active.
    stays_active: tuple[str, ...] = ()


def _released_after(released_at: str | None, taken_at: str) -> bool:
    """True only when the release is known to be later than *taken_at*."""
    try:
        return datetime.fromisoformat(str(released_at)) >= datetime.fromisoformat(taken_at)
    except (TypeError, ValueError):  # cannot tell, so the hold stays held
        return False


def merge_ledger(path: Path, registry: str, incoming: str, *, taken_at: str) -> LedgerMerge:
    """Add to the ledger *path* what *incoming*, a copy made at *taken_at*, holds and it lacks.

    A union that only appends: a hold that is active in either stays active, so no
    hold is weakened. The one exception is a release made here after the copy was:
    the copy is older than it and cannot undo it.

    Raises:
        OSError: the ledger cannot be read or written.
        UnicodeDecodeError: the ledger is not UTF-8 text, so nothing is added to it.
    """
    validate_registry_name(registry)
    with _ledger_lock(path.parent):
        present = set(split_lines(path.read_bytes().decode("utf-8")))
        records = read_ledger(path, registry)
        known = {r.hold_id for r in records}
        active = {r.hold_id for r in records if r.active}
        released = {r.hold_id: r.released_at for r in records if not r.active}
        lines: list[str] = []
        added: list[str] = []
        released_since: list[str] = []
        stays_active: list[str] = []
        for line in split_lines(incoming):
            if not line.strip() or line in present:
                continue
            record = _parse_line(line, registry, path)
            hold_id = record.hold_id
            if record.corrupt:  # reads as an active hold, so it is kept
                added.append(hold_id)
            elif record.active:
                if hold_id in active:
                    continue
                if _released_after(released.get(hold_id), taken_at):
                    released_since.append(hold_id)
                    continue
                added.append(hold_id)
                active.add(hold_id)
            elif hold_id in active:
                stays_active.append(hold_id)
                continue
            elif hold_id in known:
                continue
            known.add(hold_id)
            present.add(line)
            lines.append(line)
        if lines:
            with path.open("a+b") as f:
                for line in lines:
                    append_line(f, (line + "\n").encode("utf-8"), name=path.name)
                os.fsync(f.fileno())
    return LedgerMerge(tuple(added), tuple(released_since), tuple(stays_active))


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _ledger_lock(reg_dir: Path) -> Iterator[None]:
    """Serialize appends and release-rewrites of one ledger (POSIX advisory lock).

    Without it a release rewrite racing an append could drop the newly placed
    hold. On platforms without ``fcntl`` the lock is a no-op.
    """
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(reg_dir)
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX
        yield
        return
    path = reg_dir / _LOCK_FILENAME
    try:
        reg_dir.mkdir(parents=True, exist_ok=True)
        _share_new_lock(path)
        handle = path.open("a")
    except OSError as exc:
        raise _lock_refused(exc, path) from exc
    with handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except OSError as exc:
            raise _lock_refused(exc, path) from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _share_new_lock(path: Path) -> None:
    """Make the lock file *path*, if it is not there, open to who may write its directory.

    Whoever shares the directory must be able to lock the file, whatever the umask of
    the user who came first; write access is what an exclusive lock needs over NFS.
    Bits are only added, and only to a file made here: read and write for the owner,
    group and others that may write the directory. One who may only read it gets
    nothing, as a lock they could take would hang every delete and placement.
    """
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o666)
    except OSError:
        return  # it is there, or the open that follows says why it cannot be
    try:
        with contextlib.suppress(OSError):  # it keeps the umask's mode, which still locks
            mode = stat.S_IMODE(os.fstat(fd).st_mode)
            may_write = stat.S_IMODE(os.stat(path.parent).st_mode) & 0o222
            shared = mode | may_write | (may_write << 1)  # w, and the r beside it
            if shared != mode:
                os.fchmod(fd, shared)
    finally:
        os.close(fd)


def _open_lock(path: Path, *, create: bool = True) -> int:
    """Open the lock file *path*; read-only where it cannot be written."""
    # A pipe planted at the name must not hang, nor a link choose what gets created.
    flags = getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    if create:
        _share_new_lock(path)
    try:
        return os.open(path, os.O_RDWR | (os.O_CREAT if create else 0) | flags, 0o666)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        try:
            return os.open(path, os.O_RDONLY | flags)
        except FileNotFoundError:
            raise exc from None


class _Lock(NamedTuple):
    """An open lock file."""

    fd: int
    path: Path


@contextlib.contextmanager
def _flocked(lock: _Lock, *, exclusive: bool) -> Iterator[bool]:
    """Hold ``flock`` on *lock*; yield whether it had to wait."""
    import fcntl

    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    waited = False
    try:
        try:
            fcntl.flock(lock.fd, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            waited = True
            fcntl.flock(lock.fd, mode)
    except OSError as exc:
        raise _lock_refused(exc, lock.path) from exc
    try:
        yield waited
    finally:
        fcntl.flock(lock.fd, fcntl.LOCK_UN)  # also for a forked child that has the file


@contextlib.contextmanager
def _delete_turn(gate: _Lock) -> Iterator[None]:
    """Pass *gate*, shared where its descriptor cannot take it exclusively.

    NFS emulates ``flock`` with byte-range locks, so an exclusive one needs a
    descriptor open for writing (``EBADF``, flock(2)), which another user's lock file
    may not give. The gate only orders arrivals: a placement is excluded by the shared
    lock a delete takes next, and a shared gate still waits behind a placement.
    """
    with contextlib.ExitStack() as turn:
        try:
            turn.enter_context(_flocked(gate, exclusive=True))
        except HoldLockError as exc:
            if exc.errno != errno.EBADF:
                raise
            turn.enter_context(_flocked(gate, exclusive=False))
        yield


def _can_lock() -> bool:
    """False without ``fcntl`` (Windows): there is no lock then, as for the ledgers."""
    try:
        import fcntl  # noqa: F401
    except ImportError:  # pragma: no cover - non-POSIX
        return False
    return True


def _own_lock_root() -> Path:
    """This process's hold root, made if it is not there yet."""
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    root = canonical_holds_root()
    check_export_directory(root)
    if _can_lock():
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise _lock_refused(exc, root) from exc
    return root


def _lock_files(root: Path, opened: contextlib.ExitStack, *, own: bool, create: bool) -> (
    tuple[_Lock, _Lock] | None
):
    """``(gate, lock)`` of *root*, closed with *opened*; ``None``: it cannot be locked.

    Only the *own* root must be lockable.
    """
    locks: list[_Lock] = []
    for name in (_DELETE_GATE_FILENAME, _DELETE_LOCK_FILENAME):
        path = root / name
        try:
            fd = _open_lock(path, create=create)
        except OSError as exc:
            # A lock file that is there and does not open may be in use: refuse.
            if own or exc.errno not in _CANNOT_CREATE or os.path.lexists(path):
                raise _lock_refused(exc, path) from exc
            return None
        opened.callback(os.close, fd)
        locks.append(_Lock(fd, path))
    return locks[0], locks[1]


def _ours_to_write(directory: Path, store: Path | None) -> bool:
    """True when a delete may make an entry in *directory*.

    Not in another user's directory: the entry would be this user's, and could keep
    its owner from placing holds. Not inside the capsule *store* or a sealed capsule.
    """
    from novafabric.capsule._manifest_write import (  # noqa: PLC0415
        ManifestWriteError,
        check_export_directory,
    )

    try:
        if os.stat(directory).st_uid != os.geteuid():
            return False
        check_export_directory(directory)
    except (OSError, ManifestWriteError):
        return False
    if store is None:
        return True
    return not Path(os.path.realpath(directory)).is_relative_to(os.path.realpath(store))


def _ready_to_lock(root: Path, store: Path | None) -> bool:
    """Make another hold root if a hold could be placed there, so that one meets the lock.

    Without the directory, the first hold placed with it as home would not wait. Its
    parent is never made.
    """
    if _unlocatable(root):
        return False  # the hold readers refuse it
    if os.path.isdir(root):
        return True
    if os.path.lexists(root) or not _ours_to_write(root.parent, store):
        return False
    try:
        root.mkdir(exist_ok=True)
    except OSError as exc:
        if exc.errno not in _CANNOT_CREATE:
            raise _lock_refused(exc, root) from exc
        return False
    return True


def _delete_locks(
    extra_roots: Iterable[Path], store: Path | None, opened: contextlib.ExitStack
) -> list[tuple[_Lock, _Lock]]:
    """``(gate, lock)`` of every location a delete locks, in the order all deletes use."""
    own_root = _own_lock_root()
    if not _can_lock():
        return []
    # One entry per directory: locked twice, it deadlocks with a placement that waits.
    roots: dict[tuple[int, int], Path] = {}
    for root in hold_roots(extra_roots):  # this process's own root first
        if root == own_root or _ready_to_lock(root, store):
            info = os.stat(root)
            roots.setdefault((info.st_ino, info.st_dev), root)
    locks = []
    for _, root in sorted(roots.items()):
        own = root == own_root
        files = _lock_files(
            root, opened, own=own, create=own or _ours_to_write(root, store)
        )
        if files is not None:
            locks.append(files)
    return locks


_guarded = threading.local()


@contextlib.contextmanager
def deletion_guard(
    extra_roots: Iterable[Path] = (), *, store: Path | None = None
) -> Iterator[None]:
    """Keep hold placement out while a capsule is deleted or rewritten, or a key deleted.

    Read the holds **inside** the block, then act. Holders do not exclude each other.

    Every location of :func:`hold_roots` (*extra_roots*) is locked, one after the
    other in an order common to all deletes, so that two of them cannot wait for each
    other through two placements. Nothing is made inside the capsule *store*.

    A location other than this process's own is left unlocked when it does not exist,
    or has no lock files, and the delete may not make them: its parent is missing,
    read-only or another user's.

    Raises:
        HoldLockError: a lock cannot be taken, so nothing may be deleted.
        OSError: a location cannot be examined, so nothing may be deleted.
    """
    if getattr(_guarded, "held", False):
        yield  # a second pass of the gate would wait behind a placement that waits for us
        return
    with contextlib.ExitStack() as held:
        for gate, lock in _delete_locks(extra_roots, store, held):
            with _delete_turn(gate):
                held.enter_context(_flocked(lock, exclusive=False))
        _guarded.held = True
        try:
            yield
        finally:
            _guarded.held = False


@contextlib.contextmanager
def _no_delete_running() -> Iterator[bool]:
    """Wait for the running deletes and keep new ones out; yield whether one ran."""
    root = _own_lock_root()
    with contextlib.ExitStack() as held:
        if not _can_lock():
            yield False
            return
        files = _lock_files(root, held, own=True, create=True)
        assert files is not None  # an own root raises instead
        gate, lock = files
        with _flocked(gate, exclusive=True), _flocked(lock, exclusive=True) as waited:
            yield waited


#: What a placement that had to wait says.
WAITED_FOR_DELETE = (
    "a delete, purge, rewrite or key destruction was running, so this hold was placed "
    "after it finished: what it removed or replaced is not covered"
)


class HoldAuditUnavailableError(OSError):
    """The audit log cannot take an entry, so no hold was changed."""


@contextlib.contextmanager
def _audit_room(undone: str) -> Iterator[None]:
    """Claim room for the audit entry before the ledger changes.

    Raises:
        HoldAuditUnavailableError: the log takes no entry; the message ends with *undone*.
    """
    from novafabric.audit import audit_room, resolve_audit_log_path
    from novafabric.audit._log import AuditLogSealedError

    held = contextlib.ExitStack()
    try:
        held.enter_context(audit_room(resolve_audit_log_path()))
    except AuditLogSealedError:
        raise  # its own refusal, which callers already answer
    except OSError as exc:
        logger.error("legal hold: the audit log cannot be written (%s)", type(exc).__name__)
        # No path in the message: the API answers with it.
        raise HoldAuditUnavailableError(f"the audit log cannot be written, so {undone}") from exc
    with held:
        yield


def _audit(
    event: str,
    *,
    actor: str,
    registry: str,
    hold_id: str,
    not_recorded: Warn,
    **details: Any,
) -> None:
    """Record a change that was made. A lost record is reported, never raised: an error
    would read as if nothing had changed."""
    from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path

    try:
        AuditLog(resolve_audit_log_path()).append(
            event_type=AuditEventType(event),
            actor=actor,
            resource_id=registry,
            details={"hold_id": hold_id, **details},
        )
    except Exception as exc:  # noqa: BLE001 — the hold has changed, whatever failed here
        logger.error("legal hold: %s was not recorded (%s)", event, type(exc).__name__)
        not_recorded(
            f"{event} of {hold_id} on registry {registry!r} was done but is not recorded "
            "in the audit log. Do not repeat it; note it by hand."
        )


def _left_bytes(f: BinaryIO, size: int) -> bool:
    """Whether the ledger kept anything but line ends past *size*; unknown counts as kept."""
    try:
        f.seek(size)
        return bool(f.read().strip())
    except OSError:
        return True


def place_hold(
    registry: str,
    reason: str,
    duration_days: int | None = None,
    *,
    actor: str,
    warn: Warn = log_warning,
    not_recorded: Warn = log_warning,
) -> HoldRecord:
    """Append a new active hold to the canonical ledger and audit it (``hold.create``).

    *reason* is stored as written; *warn* gets a message when it looks like it holds a
    credential, and *not_recorded* when the hold was placed but its audit entry was lost.

    Returns only when nothing under :func:`deletion_guard` runs that did not see the hold.
    When one ran, *warn* is told (:data:`WAITED_FOR_DELETE`) and the audit entry says
    ``waited_for_delete``.

    Raises:
        HoldAuditUnavailableError: the audit log takes no entry; no hold was placed.
        HoldLockError: a lock cannot be taken; no hold was placed.
        InvalidRegistryNameError: *registry* is not a single safe path component.
        ValueError: *reason* is blank or holds a lone surrogate, or *duration_days* is
            negative.
    """
    validate_registry_name(registry)
    if not reason.strip():
        raise ValueError("reason must not be empty")
    if _encodable(reason) != reason:  # no list of holds could carry it
        raise ValueError("the reason holds a character that is not valid Unicode")
    if duration_days is not None and duration_days < 0:
        raise ValueError("duration_days must be >= 0")
    notice = credential_warning(
        {"reason": reason}, kept_in="the hold ledger and the audit log"
    )
    record = HoldRecord(
        hold_id=f"hold-{uuid.uuid4().hex[:8]}",
        registry=registry,
        reason=reason,
        duration_days=duration_days,
        created_at=datetime.now(tz=timezone.utc).isoformat(),
        released_at=None,
        source=canonical_holds_root() / registry / HOLDS_FILENAME,
    )
    reg_dir = record.source.parent
    written = torn = waited = False
    try:
        with (
            _audit_room("no hold was placed"),
            _no_delete_running() as waited,
            _ledger_lock(reg_dir),
        ):
            # When the hold takes effect, not when it was asked for.
            record = replace(record, created_at=datetime.now(tz=timezone.utc).isoformat())
            # A torn last line is ended first: glued to it, this hold would be lost.
            with record.source.open("a+b") as f:
                line = (json.dumps(record.as_dict()) + "\n").encode("utf-8")
                size = os.fstat(f.fileno()).st_size
                try:
                    append_line(f, line, name=record.source.name)
                except BaseException:
                    # What could not be cut off again takes effect like a written line.
                    torn = _left_bytes(f, size)
                    raise
                written = True
                os.fsync(f.fileno())
    finally:
        # A line in the ledger is in effect even when a later step fails, so it is recorded.
        if written or torn:
            _audit(
                "hold.create",
                actor=actor,
                registry=registry,
                hold_id=record.hold_id,
                not_recorded=not_recorded,
                reason=reason,
                duration_days=duration_days,
                **({"ledger_line": "incomplete"} if torn else {}),
                **({"waited_for_delete": True} if waited else {}),
            )
            if notice:
                warn(notice)
            if waited:
                warn(WAITED_FOR_DELETE)
    return record


def _release_in(path: Path, hold_id: str, released_at: str) -> bool:
    """Stamp ``released_at`` on every active copy of *hold_id* in one ledger."""
    with _ledger_lock(path.parent):
        lines = split_lines(path.read_text(encoding="utf-8"))
        out: list[str] = []
        changed = False
        for line in lines:
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
            except (ValueError, RecursionError):
                out.append(line)  # kept verbatim: still reads as a (corrupt) hold
                continue
            if (
                isinstance(raw, dict)
                and raw.get("hold_id") == hold_id
                and raw.get("released_at") is None
            ):
                raw["released_at"] = released_at
                changed = True
                out.append(json.dumps(raw))
            else:
                out.append(line)
        if changed:
            # Durable (fsync, rename, fsync dir): a crash must never leave an
            # empty ledger, which would read as "no holds" (X2, fail open).
            atomic_write_bytes(
                path,
                ("\n".join(out) + "\n").encode("utf-8"),
                mode=stat.S_IMODE(os.lstat(path).st_mode),
            )
    return changed


def release_hold(
    hold_id: str,
    *,
    actor: str,
    extra_roots: Iterable[Path] = (),
    not_recorded: Warn = log_warning,
) -> list[str]:
    """Release *hold_id* wherever it is active; return the registries it was released in.

    Searches the canonical root and every legacy root, so a hold placed before
    unification (by either surface) can be released from either surface.
    *not_recorded* is told when a release was done but its audit entry was lost.

    Raises:
        HoldAuditUnavailableError: the audit log takes no entry; nothing was released.
        HoldLockError: a ledger cannot be locked; it and those after it were not released.
        InvalidRegistryNameError: *hold_id* contains a path separator or ``..``.
        HoldNotFoundError: no active hold with this id exists anywhere.
        StoredRecordError: no ledger that can be read holds it, and one is not UTF-8
            text, so whether the hold exists is not known. Nothing was released.
    """
    if not hold_id or any(ch in hold_id for ch in ("/", "\\", "\x00")) or ".." in hold_id:
        raise InvalidRegistryNameError(f"invalid hold id {hold_id!r}")
    released_at = datetime.now(tz=timezone.utc).isoformat()
    registries: list[str] = []
    unread: StoredRecordError | None = None
    try:
        with _audit_room("no hold was released"):
            for registry, path, error in _ledgers(None, extra_roots):
                # Only a readable ledger can carry a release; an unreadable one stays a hold.
                if error or not _readable_file(path):
                    continue
                try:
                    released = _release_in(path, hold_id, released_at)
                except UnicodeDecodeError as exc:
                    # It protects as before, and must not block a release in another registry.
                    unread = StoredRecordError("a hold ledger cannot be read")
                    unread.add_note(f"the ledger is {str(path)!r}")
                    unread.__cause__ = exc
                    continue
                if released and registry not in registries:
                    registries.append(registry)
    finally:
        # Also when a later ledger fails: what was released by then is on record.
        for registry in registries:
            _audit(
                "hold.release",
                actor=actor,
                registry=registry,
                hold_id=hold_id,
                not_recorded=not_recorded,
            )
    if not registries and unread is not None:
        raise unread
    if not registries:
        raise HoldNotFoundError(f"Hold not found or already released: {hold_id}")
    return registries
