"""What the run lists say about each capsule's seal.

``mark_sealed`` says a ``.seal`` exists. A list route then calls
:meth:`SealListing.flag` on the rows it returns: a capsule whose seal does not
verify loses ``sealed`` and gains ``seal_invalid: true``; so does a capsule whose
seal was removed with nothing explaining it (``unsealed`` goes too). An answer that sums
runs calls :meth:`SealListing.count` instead and states how many of them do not
verify, and how many sealed runs it did not check.

Verifying hashes every evidence file, so a verdict is kept and reused while
nothing it depended on has changed: the capsule's files (inode, size, mtime and
ctime of every entry), the signing profile and the local Merkle logs. A verdict
is not kept when a file changed too close to the check for a timestamp to tell
a later write apart, or when the profile adds checks that depend on the time or
on further files (a CA bundle, CRLs, TSA anchors, a Postgres log). A kept
verdict also expires.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from novafabric.capsule._manifest_write import is_sealed
from novafabric.compliance.export._seal_guard import seal_verdict_for_reading
from novafabric.serve.capsule_loader import SEALED_FIELD, UNSEALED_FIELD
from novafabric.trust.novaseal.config import load_signing_profile
from novafabric.trust.novaseal.log_location import normalize_location
from novafabric.trust.novaseal.removed_seal import ConfiguredLog

#: The capsule file a run tree reads a node's parent and role from.
MEMBERSHIP_FILE = "capsule.json"
#: Additive optional field of a listed run: present (``true``) only when the
#: capsule carries a seal that does not verify.
SEAL_INVALID_FIELD = "seal_invalid"
#: Additive optional fields of an answer that sums runs, each present only when
#: not zero: runs whose seal does not verify, and sealed runs left unchecked.
SEAL_INVALID_COUNT_FIELD = "seal_invalid_count"
SEAL_UNCHECKED_COUNT_FIELD = "seal_unchecked_count"
#: Most sealed capsules one summed answer verifies.
MAX_AGGREGATE_SEAL_CHECKS = 1000
#: A write this soon before a check may not move the file's timestamps again.
RACY_WINDOW_NS = 2_000_000_000
CACHE_TTL_S = 300.0
CACHE_ENTRIES = 4096

_Stat = tuple[str, int, int, int, int, int]


def _stat_entry(path: str, name: str) -> _Stat:
    st = os.lstat(path)
    return (name, st.st_mode, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _tree_state(capsule_dir: Path) -> list[_Stat]:
    """One entry per file and directory, links not followed. Raises OSError."""

    def _fail(error: OSError) -> None:
        raise error

    root = os.fspath(capsule_dir)
    state = [_stat_entry(root, ".")]
    for base, dirs, files in os.walk(root, onerror=_fail):
        dirs.sort()
        for name in sorted(dirs + files):
            path = os.path.join(base, name)
            state.append(_stat_entry(path, os.path.relpath(path, root)))
    return state


def _trust_state(profile: Any) -> str | None:
    """What a verdict depends on outside the capsule, or None when it cannot be kept."""
    if profile is None:
        return "no profile"
    if profile.ca_bundle or profile.crl_dir or profile.tsa_ca_certs:
        return None
    logs: list[tuple[str, _Stat | None]] = []
    for location in (profile.merkle_db, *profile.previous_merkle_dbs):
        resolved = normalize_location(location)
        if isinstance(resolved, str):  # a Postgres log: no file to watch
            return None
        for path in (str(resolved), f"{resolved}-wal"):
            try:
                logs.append((path, _stat_entry(path, path)))
            except FileNotFoundError:
                logs.append((path, None))
    return repr((profile, logs))


def _removed(capsule_dir: Path, log: ConfiguredLog) -> bool:
    """A capsule with no ``.seal`` whose seal was removed. Hashes nothing, so no cap."""
    if is_sealed(capsule_dir):
        return False
    return seal_verdict_for_reading(capsule_dir, run_log=log).coverage == "invalid"


def _mark_invalid(row: dict[str, Any]) -> None:
    row.pop(SEALED_FIELD, None)
    row.pop(UNSEALED_FIELD, None)
    row[SEAL_INVALID_FIELD] = True


@dataclass(frozen=True)
class SealCounts:
    """What the seals of the runs behind a summed answer say."""

    invalid: int = 0
    unchecked: int = 0

    def fields(self) -> dict[str, int]:
        """The response fields; a zero count adds none."""
        counts = {
            SEAL_INVALID_COUNT_FIELD: self.invalid,
            SEAL_UNCHECKED_COUNT_FIELD: self.unchecked,
        }
        return {name: value for name, value in counts.items() if value}


class SealListing:
    """Flags listed runs whose seal does not verify. Thread-safe; never raises."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._kept: OrderedDict[str, tuple[str, float, str]] = OrderedDict()
        self._lock = threading.Lock()

    def flag(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Replace ``sealed`` with ``seal_invalid`` on each row whose seal is invalid."""
        sealed = []
        log = ConfiguredLog()
        for row in rows:
            if not isinstance(path := row.get("capsule_path"), str) or not path:
                continue
            if is_sealed(Path(path)):
                sealed.append((row, Path(path)))
            elif _removed(Path(path), log):
                _mark_invalid(row)
        if not sealed:
            return rows
        loader, trust = self._profile()
        for row, capsule_dir in sealed:
            if self._coverage(capsule_dir, loader, trust) == "invalid":
                _mark_invalid(row)
        return rows

    def membership(self, capsule_paths: Iterable[object]) -> dict[str, bool]:
        """Which sealed capsules' ``capsule.json`` a valid seal covers.

        ``{path: True}`` when the seal verifies and names ``capsule.json`` (a valid
        seal that leaves it out, an edit since sealing, a broken seal: ``False``).
        A capsule that was never sealed is not in the answer: there is nothing to check.
        """
        paths = [Path(p) for p in dict.fromkeys(capsule_paths) if isinstance(p, str) and p]
        log = ConfiguredLog()
        removed = {str(path): False for path in paths if _removed(path, log)}
        sealed = [path for path in paths if is_sealed(path)]
        if not sealed:
            return removed
        loader, trust = self._profile()
        return removed | {
            str(capsule_dir): self._coverage(capsule_dir, loader, trust) == "bound"
            for capsule_dir in sealed
        }

    @staticmethod
    def _profile() -> tuple[Callable[[], Any], str | None]:
        try:
            profile = load_signing_profile()
            return (lambda: profile), _trust_state(profile)
        except Exception:  # noqa: BLE001 — a profile that cannot be used verifies nothing
            return load_signing_profile, None

    def count(self, capsule_paths: Iterable[object]) -> SealCounts:
        """:meth:`invalid_among` as counts, for an answer that sums runs."""
        invalid, unchecked = self.invalid_among(capsule_paths)
        return SealCounts(invalid=len(invalid), unchecked=unchecked)

    def invalid_among(self, capsule_paths: Iterable[object]) -> tuple[list[str], int]:
        """The invalid-seal paths among *capsule_paths*, and the unchecked count.

        *capsule_paths* is given newest first. At most
        :data:`MAX_AGGREGATE_SEAL_CHECKS` sealed capsules are verified; the older
        sealed ones are counted as unchecked.
        """
        invalid, unchecked = self.check_among(capsule_paths)
        return invalid, len(unchecked)

    def check_among(self, capsule_paths: Iterable[object]) -> tuple[list[str], list[str]]:
        """:meth:`invalid_among`, naming the unchecked paths instead of counting them."""
        paths = [p for p in dict.fromkeys(capsule_paths) if isinstance(p, str) and p]
        sealed = [path for path in paths if is_sealed(Path(path))]
        unchecked = sealed[MAX_AGGREGATE_SEAL_CHECKS:]
        # flag() checks every unsealed path; only the sealed ones are capped.
        skipped = set(unchecked)
        rows: list[dict[str, Any]] = [{"capsule_path": p} for p in paths if p not in skipped]
        self.flag(rows)
        invalid = [row["capsule_path"] for row in rows if row.get(SEAL_INVALID_FIELD)]
        return invalid, unchecked

    def _coverage(
        self, capsule_dir: Path, loader: Callable[[], Any], trust: str | None
    ) -> str:
        """``seal_verdict_for_reading(...).coverage``, with ``capsule.json`` to be covered.

        Only ``"invalid"`` is a broken seal; a valid seal that leaves ``capsule.json``
        out is ``"unbound"``, which the run lists do not flag.
        """
        key = str(capsule_dir)
        started_ns = time.time_ns()
        digest, settled = None, False
        if trust is not None:
            try:
                state = _tree_state(capsule_dir)  # before the check, never after it
            except OSError:
                pass
            else:
                digest = hashlib.sha256(repr((trust, state)).encode()).hexdigest()
                settled = max(entry[5] for entry in state) < started_ns - RACY_WINDOW_NS
                with self._lock:
                    kept = self._kept.get(key)
                if kept is not None and kept[0] == digest and self._clock() < kept[1]:
                    return kept[2]
        coverage: str = seal_verdict_for_reading(
            capsule_dir, must_cover=(MEMBERSHIP_FILE,), profile_loader=loader
        ).coverage
        with self._lock:
            if digest is not None and settled:
                self._kept[key] = (digest, self._clock() + CACHE_TTL_S, coverage)
                self._kept.move_to_end(key)
                while len(self._kept) > CACHE_ENTRIES:
                    self._kept.popitem(last=False)
            else:
                self._kept.pop(key, None)
        return coverage
