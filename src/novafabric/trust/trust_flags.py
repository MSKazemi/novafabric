"""The trust flags of a capsule, for an answer that is not ``nova verify``'s own.

The batch export manifest and the Sigstore answers each check one thing (a member's
bytes, a manifest's signature). These flags travel with them, so a reader can tell a
checked capsule from an unchecked one and sees what the capture recorded about itself.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric._capsule_incomplete import incomplete_capsule_kind
from novafabric._oneline import visible

#: ``verified``: a seal is there and holds. ``absent``: no seal, so nothing was checked
#: against one. ``invalid``: a seal is there (or was removed) and fails.
SealCheck = Literal["verified", "absent", "invalid"]

_MAX_MANIFEST_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class CaptureFlags:
    """What the capture recorded about itself in ``capsule.yaml``."""

    capture_incomplete: bool = False
    capture_tampered: str | None = None

    def problems(self) -> list[str]:
        found = []
        if self.capture_incomplete:
            found.append("capture_incomplete: the capture stopped before it finished")
        if self.capture_tampered is not None:
            found.append(
                "capture_tampered: the capture recorded tampering by the workload "
                f"({visible(self.capture_tampered)})"
            )
        return found


@dataclass(frozen=True)
class TrustFlags:
    seal_check: SealCheck
    #: The :data:`~novafabric.trust.novaseal.capsule_verify.SEAL_REASONS` code of an
    #: ``invalid`` seal; else None.
    seal_reason: str | None
    capture: CaptureFlags

    def problems(self) -> list[str]:
        """Why a capsule with these flags must not be answered as passing."""
        found = []
        if self.seal_check == "invalid":
            found.append(f"the capsule's seal failed verification (reason: {self.seal_reason})")
        return found + self.capture.problems()

    def fields(self) -> dict[str, Any]:
        """The additive fields of a JSON answer."""
        return {"seal_check": self.seal_check, **asdict(self.capture)}

    def seal_line(self) -> str:
        said = {
            "verified": "verified",
            "absent": "not checked (the capsule carries no seal)",
            "invalid": f"FAILED ({self.seal_reason})",
        }[self.seal_check]
        return f"Capsule seal: {said}"


def capture_flags(capsule_dir: Path) -> CaptureFlags:
    """The capture's own flags. An unreadable manifest is another check's to report."""
    return CaptureFlags(
        capture_incomplete=incomplete_capsule_kind(capsule_dir) is not None,
        capture_tampered=_tampered(capsule_dir),
    )


def capsule_trust_flags(capsule_dir: Path) -> TrustFlags:
    """The flags of *capsule_dir*, its seal judged as every list and page judges it."""
    from novafabric.compliance.export._seal_guard import seal_verdict_for_reading  # noqa: PLC0415

    verdict = seal_verdict_for_reading(capsule_dir)
    check: SealCheck = (
        "invalid"
        if verdict.coverage == "invalid"
        else "absent"
        if verdict.coverage == "absent"
        else "verified"
    )
    return TrustFlags(
        seal_check=check,
        seal_reason=verdict.reason if check == "invalid" else None,
        capture=capture_flags(capsule_dir),
    )


def pair_trust(
    dir_a: Path, dir_b: Path, label_a: str, label_b: str
) -> dict[str, Any]:
    """The additive fields of a comparison; empty when neither side has a problem."""
    block: dict[str, Any] = {}
    warnings: list[str] = []
    for side, capsule_dir, label in (("a", dir_a, label_a), ("b", dir_b, label_b)):
        flags = capsule_trust_flags(capsule_dir)
        block[side] = {**flags.fields(), "seal_reason": flags.seal_reason}
        warnings.extend(f"{visible(label)}: {problem}" for problem in flags.problems())
    return {"trust": block, "trust_warnings": warnings} if warnings else {}


def _tampered(capsule_dir: Path) -> str | None:
    try:
        raw = read_capsule_file(
            capsule_dir,
            "capsule.yaml",
            operation="trust flags",
            max_bytes=_MAX_MANIFEST_BYTES,
        )
        manifest = _bounded_yaml.safe_load(raw.decode("utf-8", "replace"))
    except (OSError, CapsuleEntryError, ValueError, yaml.YAMLError):
        return None
    metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
    value = metadata.get("capture_tampered") if isinstance(metadata, dict) else None
    return str(value) if value else None
