"""Check the capsules a forensic timeline names against their seals (ADR-0155 D1).

``nova forensics timeline`` orders event records that a caller wrote into a JSON document. Each
record names a ``source_capsule``, but nothing in the merge core opens that capsule: a document
written by hand, or edited after the fact, renders exactly like one collected from sealed
evidence. :func:`check_sources` closes the part of that gap NovaFabric can close offline — for
every distinct capsule the timeline names, it looks the capsule up under a caller-given root and
verifies its seal the way ``nova verify`` does, from the capsule alone (no network). A capsule
with no ``.seal/`` is also asked about a removed seal, as ``nova verify`` asks: that reads this
host's configured log, and a removed seal is ``failed``, not ``unsealed``.

What a ``verified`` status establishes, and what it does not:

- it does: a directory of that name exists under the root, it is sealed, and its seal verifies;
- it does not: that the event records in the document match that capsule's contents. The
  records stay caller-supplied; only the capsule they cite is checked.

Every check is read-only and bounded: at most :data:`MAX_SOURCE_CHECKS` distinct capsules are
verified, and any beyond the cap are reported ``not-checked``, never silently dropped.
"""
from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from novafabric._oneline import visible
from novafabric._safe_path import PathEscapeError, UnsafePathSegmentError, safe_child
from novafabric.trust.novaseal.removed_seal import (
    ConfiguredLog,
    removed_seal_finding_here,
    removed_seal_not_checked,
    unexplained_seal_finding,
)

#: Upper bound on distinct capsules verified for one timeline. Verifying a capsule reads and
#: hashes its files, so an unbounded document would turn a read-only view into an unbounded scan.
MAX_SOURCE_CHECKS = 1000

SourceStatus = Literal["verified", "failed", "unsealed", "missing", "unsafe-name", "not-checked"]

#: Statuses that mean the cited capsule was not shown to be sealed evidence.
UNVERIFIED_STATUSES: frozenset[str] = frozenset(
    {"failed", "unsealed", "missing", "unsafe-name", "not-checked"}
)


class SourceCheck(BaseModel):
    """The outcome of checking one ``source_capsule`` the timeline cites."""

    capsule: str
    status: SourceStatus
    detail: str | None = None  # a short reason; never file contents


#: (capsule_dir) -> (valid, first error or None). Injected in tests; defaults to NovaSeal.
Verifier = Callable[[Path], tuple[bool, str | None]]


def _novaseal_verifier(capsule_dir: Path) -> tuple[bool, str | None]:
    from novafabric.trust.novaseal.capsule_verify import verify_capsule  # noqa: PLC0415

    report = verify_capsule(capsule_dir, None)
    if report.valid:
        return True, None
    errors = report.all_errors()
    return False, (str(errors[0]) if errors else "seal verification failed")


def _check_one(root: Path, name: str, verifier: Verifier, log: ConfiguredLog) -> SourceCheck:
    try:
        directory = safe_child(root, name, field="source_capsule")
    except (UnsafePathSegmentError, PathEscapeError) as exc:
        return SourceCheck(capsule=name, status="unsafe-name", detail=str(exc))
    try:
        mode = os.lstat(directory).st_mode
    except FileNotFoundError:
        return SourceCheck(capsule=name, status="missing", detail=f"no capsule named {name!r}")
    except OSError as exc:
        return SourceCheck(capsule=name, status="failed", detail=f"not readable: {exc.strerror}")
    if not stat.S_ISDIR(mode):
        return SourceCheck(capsule=name, status="failed", detail="not a capsule directory")
    try:
        seal_mode: int | None = os.lstat(directory / ".seal").st_mode
    except FileNotFoundError:
        seal_mode = None
    except OSError as exc:
        return SourceCheck(
            capsule=name, status="failed", detail=f".seal not readable: {exc.strerror}"
        )
    if seal_mode is None:
        try:
            removed = unexplained_seal_finding(directory) or removed_seal_finding_here(
                directory, log
            )
        except Exception as exc:  # noqa: BLE001 - one capsule must not abort the timeline
            return SourceCheck(
                capsule=name, status="failed", detail=f"verification error: {type(exc).__name__}"
            )
        if removed is not None:
            return SourceCheck(capsule=name, status="failed", detail=visible(removed))
        not_checked = removed_seal_not_checked(directory, log)
        return SourceCheck(
            capsule=name,
            status="unsealed",
            detail="no .seal/ directory" + (f"; {not_checked}" if not_checked else ""),
        )
    if not stat.S_ISDIR(seal_mode):
        # NovaFabric never writes a linked or special .seal: it is refused, not followed.
        return SourceCheck(
            capsule=name, status="failed", detail=".seal is a link or not a directory"
        )
    try:
        valid, error = verifier(directory)
    except Exception as exc:  # noqa: BLE001 - one unreadable capsule must not abort the timeline
        return SourceCheck(
            capsule=name, status="failed", detail=f"verification error: {type(exc).__name__}"
        )
    if valid:
        return SourceCheck(capsule=name, status="verified")
    return SourceCheck(capsule=name, status="failed", detail=error)


def check_sources(
    capsule_names: Iterable[str],
    root: Path,
    *,
    verifier: Verifier | None = None,
    limit: int = MAX_SOURCE_CHECKS,
) -> list[SourceCheck]:
    """Check every distinct capsule in *capsule_names* under *root*; sorted by capsule name.

    Never raises for a missing, unsealed, tampered or oddly named capsule: each outcome is a
    :class:`SourceCheck`. Capsules past *limit* (in sorted order) are ``not-checked``.
    """
    check = verifier if verifier is not None else _novaseal_verifier
    results: list[SourceCheck] = []
    log = ConfiguredLog()  # read once for this timeline
    for index, name in enumerate(sorted(set(capsule_names))):
        if index >= limit:
            results.append(
                SourceCheck(
                    capsule=name,
                    status="not-checked",
                    detail=f"over the limit of {limit} capsules checked per timeline",
                )
            )
            continue
        results.append(_check_one(root, name, check, log))
    return results


def unverified_gaps(checks: Iterable[SourceCheck]) -> list[str]:
    """One gap line per capsule that was not shown to be sealed evidence."""
    return [
        f"source capsule {c.capsule}: {c.status}" + (f" ({c.detail})" if c.detail else "")
        for c in checks
        if c.status in UNVERIFIED_STATUSES
    ]
