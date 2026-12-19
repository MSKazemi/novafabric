"""The capsule files an audit bundle hands to an auditor.

``nova audit bundle`` and the dashboard's bundle route both use it, so neither can
export what the other refuses.
"""

from __future__ import annotations

from pathlib import Path

from novafabric._capsule_fs import list_capsule, read_capsule_file
from novafabric.compliance.audit.models import AuditReport
from novafabric.compliance.export._seal_guard import (
    all_seals_valid_or_refuse,
    files_outside_seal,
    note_seal_limits,
)

_OPERATION = "an audit bundle"


def contributing_capsules(report: AuditReport) -> set[str]:
    """Ids of the capsules the report rests on."""
    ids: set[str] = set()
    for coverage in report.coverages:
        ids.update(coverage.capsule_ids)
        # Not scored, but still handed to the auditor; the report says which they are.
        ids.update(coverage.integrity_not_established_capsule_ids)
    return ids


def collect_evidence(capsules_root: Path, report: AuditReport) -> list[tuple[str, bytes]]:
    """``(archive name, bytes)`` of every file the bundle carries.

    Everything is read here, before an archive is opened, so a refusal writes nothing.
    A file no seal covers is left out.

    Raises:
        CapsuleSealInvalidError: the report reads every capsule, so one whose ``.seal``
            fails verification refuses the whole bundle.
        CapsuleEntryError: a contributing capsule holds a symbolic link or another
            entry that is not read.
    """
    if not capsules_root.is_dir():
        return []
    all_seals_valid_or_refuse(sorted(d for d in capsules_root.iterdir() if d.is_dir()))
    wanted = contributing_capsules(report)
    evidence: list[tuple[str, bytes]] = []
    for capsule_dir in sorted(capsules_root.iterdir()):
        if capsule_dir.name not in wanted or not capsule_dir.is_dir():
            continue
        outside = files_outside_seal(capsule_dir)
        note_seal_limits(capsule_dir, outside, run=capsule_dir.name)
        listing = list_capsule(capsule_dir, operation=_OPERATION)
        left_out = {f.path for f in outside}
        for rel in (r for r in listing.files if r not in left_out):
            data = read_capsule_file(listing.root, rel, operation=_OPERATION)
            evidence.append((f"capsules/{capsule_dir.name}/{rel}", data))
    return evidence
