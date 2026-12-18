"""Scan what a capsule holds outside its seal.

``redaction-proof.json`` records the scan made at capture. It says nothing about a
file added after sealing, and what it says about an edited file is about other
bytes. Those files are read here with the same rule pack.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric.capture.secrets import rule_severity, scan_text_rule_ids

#: A larger file outside the seal is reported as not scanned.
MAX_SCAN_BYTES = 16 * 1024 * 1024
_OPERATION = "nova scan-secrets"
_PROOF = "redaction-proof.json"


@dataclass(frozen=True)
class OutsideSealScan:
    """What the seal does not cover, and what the rules find in it."""

    added: tuple[str, ...] = ()
    #: Sealed files whose bytes no longer match the sealed digest.
    tampered: tuple[str, ...] = ()
    findings: list[dict[str, Any]] = field(default_factory=list)
    #: Files among the above that could not be scanned.
    not_scanned: tuple[str, ...] = ()


def scan_outside_seal(capsule_dir: Path) -> OutsideSealScan:
    """Scan every added or edited file. Read-only; empty for a fully covered capsule."""
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        capsule_digest_binding,
    )

    binding = capsule_digest_binding(capsule_dir)
    if binding is None:
        return OutsideSealScan()
    added = tuple(sorted({*binding.unlisted, *binding.unsealed_refs}))
    tampered = tuple(sorted(binding.mismatched))
    findings: list[dict[str, Any]] = []
    not_scanned: list[str] = []
    for name in (*added, *tampered):
        if name == _PROOF:
            continue  # holds digests of matches, never the matched text
        path = capsule_dir / name
        try:
            if path.stat().st_size > MAX_SCAN_BYTES:
                not_scanned.append(name)
                continue
            data = read_capsule_file(capsule_dir, name, operation=_OPERATION)
        except (CapsuleEntryError, OSError):
            not_scanned.append(name)
            continue
        findings.extend(
            {
                "rule_id": rule_id,
                "severity": rule_severity(rule_id),
                "target_ref": name,
                "redaction_strategy": "none (outside the seal)",
                "outside_seal": True,
            }
            for rule_id in scan_text_rule_ids(data.decode("utf-8", errors="replace"))
        )
    return OutsideSealScan(added, tampered, findings, tuple(not_scanned))
