"""ADR-0336 D3: does a sealed capsule's seal verify, and do its files still match?

The same verification ``nova verify`` runs, with the anchors ``novaseal.yaml``
configures. No signer is required here, so a seal that verifies may be anyone's:
the report carries the signer trust level beside the integrity state.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from novafabric._oneline import PATH_LIMIT, one_line, visible
from novafabric.assure.models import FAILING_INTEGRITY, IntegrityState

#: Most differences named one by one; the rest are counted.
_MAX_REASONS = 10


@dataclass(frozen=True)
class IntegrityResult:
    state: IntegrityState
    reasons: list[str] = field(default_factory=list)
    signer_trust: str = "not_checked"
    #: Files in the capsule that a verifying seal does not cover (added after sealing).
    not_covered: list[str] = field(default_factory=list)
    #: The signed manifest or capsule.yaml says the capture stopped part way. It is a
    #: completeness gap, not a fault of the seal.
    capture_incomplete: bool = False


def _bounded(names: list[str]) -> list[str]:
    """Sorted, one-line names, at most ``_MAX_REASONS`` of them and a count of the rest."""
    lines = [one_line(n, PATH_LIMIT) for n in sorted(names)]
    if len(lines) > _MAX_REASONS:
        lines[_MAX_REASONS:] = [f"and {len(lines) - _MAX_REASONS} more"]
    return lines


def _failed(state: IntegrityState, reasons: list[str]) -> IntegrityResult:
    assert state in FAILING_INTEGRITY
    lines = [one_line(r, PATH_LIMIT) for r in reasons]
    if len(lines) > _MAX_REASONS:
        lines[_MAX_REASONS:] = [f"and {len(lines) - _MAX_REASONS} more"]
    return IntegrityResult(state, lines)


def _is_directory(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def check_integrity(capsule_dir: Path) -> IntegrityResult:
    """The integrity of *capsule_dir*. Never raises."""
    try:
        return _check(capsule_dir)
    except Exception as exc:  # noqa: BLE001 — a check that cannot run is not a pass
        return _failed("unverifiable", [f"the seal check did not run ({type(exc).__name__})"])


def _check(capsule_dir: Path) -> IntegrityResult:
    from novafabric.trust.novaseal.capsule_verify import (
        capsule_digest_binding,
        verify_capsule,
    )
    from novafabric.trust.novaseal.config import load_signing_profile

    if not _is_directory(capsule_dir / ".seal"):
        # Absent, or something that is not a seal directory (never followed).
        unread = capsule_digest_binding(capsule_dir)
        if unread is None:
            from novafabric.trust.novaseal.removed_seal import (  # noqa: PLC0415
                CONFIG_NOT_USABLE,
                ConfiguredLog,
                removed_seal_finding_here,
                removed_seal_not_checked,
                unexplained_seal_finding,
            )

            log = ConfiguredLog()  # one read for both questions
            removed = unexplained_seal_finding(capsule_dir) or removed_seal_finding_here(
                capsule_dir, log
            )
            if removed is None:
                not_checked = removed_seal_not_checked(capsule_dir, log)
                if not_checked == CONFIG_NOT_USABLE:
                    # Somebody configured sealing here, and nobody knows which log to ask. A
                    # gate that reads the exit code must not take that for "never sealed".
                    return _failed("unverifiable", [not_checked])
                return IntegrityResult("unsealed", [not_checked] if not_checked else [])
            # Not through _failed: it clips a line, and the finding ends in its verdict.
            return IntegrityResult("seal_invalid", [visible(removed)])
        return _failed("unverifiable", unread.failure_reasons())

    report = verify_capsule(capsule_dir, load_signing_profile())
    binding = report.binding
    compared = binding.manifest_present or binding.digests_present
    if not binding.ok:
        return _failed(
            "digest_mismatch" if compared else "unverifiable", binding.failure_reasons()
        )
    if not report.seal_valid:
        return _failed("seal_invalid" if compared else "unverifiable", report.all_errors())
    if not binding.digests_present:
        return _failed(
            "unbound_evidence",
            ["the seal was made without evidence digests, so it covers none of the files"],
        )
    from novafabric.trust.novaseal.capsule_verify import files_not_covered

    return IntegrityResult(
        "digests_match",
        signer_trust=report.result.identity_trust,
        not_covered=_bounded(list(files_not_covered(binding))),
        capture_incomplete=report.capture_incomplete,
    )


def uncovered_evidence(capsule_dir: Path) -> Callable[[Path, str], bool]:
    """``f(capsule_dir, name)``: True when the capsule's seal does not cover *name*.

    Nothing is uncovered in an unsealed capsule. A readable seal made before
    per-file digests covers only ``capsule.yaml``; a broken seal covers nothing.
    Never raises: a comparison that cannot run covers nothing.
    """
    try:
        from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
            capsule_digest_binding,
            files_not_covered,
            seal_is_broken,
        )

        binding = capsule_digest_binding(capsule_dir)
        excluded = None if binding is None else files_not_covered(binding)
        names_files = binding is not None and binding.digests_present
        broken = binding is not None and seal_is_broken(binding)
    except Exception:  # noqa: BLE001 — a check that cannot run is not a match
        excluded, names_files, broken = frozenset(), False, True

    def _uncovered(root: Path, name: str) -> bool:
        if excluded is None or (name == "capsule.yaml" and not broken):
            return False
        if not names_files:
            return os.path.lexists(root / name)
        return name in excluded

    return _uncovered
