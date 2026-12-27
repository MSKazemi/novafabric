"""The capsule files an audit bundle hands to an auditor.

``nova audit bundle`` and the dashboard's bundle route both use it, so neither can
export what the other refuses.
"""

from __future__ import annotations

import os
from pathlib import Path

from novafabric._capsule_fs import (
    CapsuleFileTooLargeError,
    capsule_roots_held,
    check_capsule_root_pins,
    list_capsule,
    read_capsule_file,
)
from novafabric._safe_path import is_reserved_store_name
from novafabric.compliance.audit.models import AuditReport
from novafabric.compliance.export._left_out import is_hidden
from novafabric.compliance.export._redaction_gate import refuse_unredacted
from novafabric.compliance.export._seal_guard import (
    all_seals_valid_or_refuse,
    files_outside_seal,
    note_seal_limits,
)

_OPERATION = "an audit bundle"


class AuditBundleTooLargeError(Exception):
    """The files the bundle would carry are over the caller's byte limit."""

    def __init__(self, limit: int, found: int) -> None:
        super().__init__(f"audit bundle files are {found} bytes, over {limit}")
        self.limit = limit
        self.found = found


def contributing_capsules(report: AuditReport) -> set[str]:
    """Ids of the capsules the report rests on."""
    ids: set[str] = set()
    for coverage in report.coverages:
        ids.update(coverage.capsule_ids)
        # Not scored, but still handed to the auditor; the report says which they are.
        ids.update(coverage.integrity_not_established_capsule_ids)
    return ids


def collect_evidence(
    capsules_root: Path,
    report: AuditReport,
    *,
    max_bytes: int | None = None,
    hidden_left_out: dict[str, int] | None = None,
    allow_unsafe_skips: bool = False,
) -> list[tuple[str, bytes]]:
    """``(archive name, bytes)`` of every file the bundle carries.

    Everything is read here, before an archive is opened, so a refusal writes nothing.
    A file no seal covers is left out.

    Args:
        hidden_left_out: given, files hidden by their name are left out too, and their
            number is added here under the capsule's id. For a caller who may not read
            the whole capsule; ``nova audit bundle`` never passes it.
        allow_unsafe_skips: carry capsules whose redaction is skipped or unproven.

    Raises:
        CapsuleSealInvalidError: the report reads every capsule, so one whose ``.seal``
            fails verification refuses the whole bundle.
        CapsuleEntryError: a contributing capsule holds a symbolic link or another
            entry that is not read.
        AuditBundleTooLargeError: the files are over *max_bytes* together; from their
            sizes, before any is read.
        UnsafeSkipsExportError: a contributing capsule's redaction is skipped or
            unproven, and *allow_unsafe_skips* is not set.
    """
    if not capsules_root.is_dir():
        return []
    wanted = contributing_capsules(report)
    # Held from the seal check to the last read: one swapped in between has no seal checked.
    with capsule_roots_held(
        *(d for d in sorted(capsules_root.iterdir()) if d.name in wanted and d.is_dir())
    ):
        evidence = _read_evidence(
            capsules_root, wanted, max_bytes, hidden_left_out, allow_unsafe_skips
        )
        check_capsule_root_pins(operation=_OPERATION)
    return evidence


def _read_evidence(
    capsules_root: Path,
    wanted: set[str],
    max_bytes: int | None,
    hidden_left_out: dict[str, int] | None,
    allow_unsafe_skips: bool,
) -> list[tuple[str, bytes]]:
    all_seals_valid_or_refuse(sorted(
        d for d in capsules_root.iterdir() if d.is_dir() and not is_reserved_store_name(d.name)
    ))
    carried: list[tuple[str, Path, str]] = []  # archive name, capsule root, file
    contributing: list[Path] = []
    for capsule_dir in sorted(capsules_root.iterdir()):
        if capsule_dir.name not in wanted or not capsule_dir.is_dir():
            continue
        contributing.append(capsule_dir)
        outside = files_outside_seal(capsule_dir)
        note_seal_limits(capsule_dir, outside, run=capsule_dir.name)
        listing = list_capsule(capsule_dir, operation=_OPERATION)
        left_out = {f.path for f in outside}
        for rel in (r for r in listing.files if r not in left_out):
            if hidden_left_out is not None and is_hidden(rel):
                hidden_left_out[capsule_dir.name] = hidden_left_out.get(capsule_dir.name, 0) + 1
                continue
            carried.append((f"capsules/{capsule_dir.name}/{rel}", listing.root, rel))
    if max_bytes is not None:
        found = sum(os.lstat(root / rel).st_size for _, root, rel in carried)
        if found > max_bytes:
            raise AuditBundleTooLargeError(max_bytes, found)
    for capsule_dir in contributing:  # after the size check: it reads each proof whole
        refuse_unredacted(
            capsule_dir, allow_unsafe_skips=allow_unsafe_skips, operation=_OPERATION
        )
    evidence: list[tuple[str, bytes]] = []
    left = max_bytes
    for name, root, rel in carried:
        try:
            data = read_capsule_file(root, rel, operation=_OPERATION, max_bytes=left)
        except CapsuleFileTooLargeError as exc:  # grew since it was measured
            assert max_bytes is not None
            raise AuditBundleTooLargeError(max_bytes, max_bytes + 1) from exc
        if left is not None:
            left -= len(data)
        evidence.append((name, data))
    return evidence
