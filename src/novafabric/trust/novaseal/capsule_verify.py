"""Verify a sealed capsule *directory* — the one path every surface uses.

``verify_seal_dir`` verifies ``.seal/`` on its own: the signature, the RFC 3161
token and the Merkle log entry. It never opens the capsule around it, so it
cannot tell whether the signed manifest describes the directory it sits in.
ADR-0251 adds that binding (``capsule.yaml`` against the signed payload,
``evidence_digests`` against the files, the log entry's ``capsule_id`` against
the payload hash), and ADR-0055/ADR-0070 add the optional signer and TSA chain
checks against operator anchors.

Until audit H1 (2026-10-22) those extra checks lived in ``cli/verify.py`` only.
The trust radar, the dashboard Seal tab and ``POST /api/runs/{id}/verify``
called the NovaSeal checks alone, so a capsule edited after sealing — or one
carrying another capsule's genuine ``.seal/`` — read as ``attested`` there while
``nova verify`` exited 1. :func:`verify_capsule` is now the single
implementation; the CLI only prints what it returns.

Offline and read-only: no network, no log is created (ADR-0297 S2).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import os
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

from novafabric._bounded_read import read_regular_bytes
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleRootChangedError,
    find_capsule_special_entries,
    open_capsule_file,
    read_capsule_file,
    walk_capsule_modes,
)
from novafabric._capsule_incomplete import (
    capture_incomplete_note,
    incomplete_capsule_message,
    manifest_marks_incomplete,
)
from novafabric._capsule_manifest import (
    MANIFEST_NAMES,
    entry_exists,
    parse_manifest_bytes,
    sealed_manifest_name,
)
from novafabric._oneline import visible
from novafabric.trust.novaseal import (
    VerificationResult,
    timestamp_trust_for,
    unanchored_claims,
    verify_seal_dir,
)
from novafabric.trust.novaseal._quoted import (
    FILE_NAME,
    SHA256_HEX,
    UNNAMED_FILE,
    Reason,
    is_name_path,
    own_field,
    own_file,
    plain_line,
    quoted,
)
from novafabric.trust.novaseal.envelope import SEAL_METADATA_KEY, extract_payload

if TYPE_CHECKING:
    from novafabric.trust.novaseal.merkle import MerkleTrees

__all__ = [
    "AnchorCheck",
    "CapsuleBinding",
    "CapsuleVerification",
    "SealCoverage",
    "SealStatus",
    "capsule_binding",
    "capsule_seal_coverage",
    "capsule_seal_status",
    "derive_capsule_id",
    "read_capsule_tsr",
    "signer_chain_check",
    "tsa_chain_check",
    "unsealed_substitutes",
    "verify_capsule",
]

_OPERATION = "nova verify"

logger = logging.getLogger(__name__)
# Bounds for the small structured files read whole (R6: no unbounded read of a
# capsule file). Evidence files are hashed in chunks, never read whole.
_MAX_ENVELOPE_BYTES = 16 * 1024 * 1024
_MAX_LOG_ENTRY_BYTES = 1024 * 1024
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_HASH_CHUNK = 1 << 20

_NO_TOKEN_REASON = (
    "no RFC 3161 token (manifest.dsse.tsr) although TSA trust anchors are "
    "configured; the token is not covered by the DSSE signature, so a missing "
    "one cannot be told apart from a deleted one"
)


#: The files a seal consists of. Anything else under ``.seal/`` is not part of it,
#: and is listed as not covered like any other added file.
SEAL_MEMBERS: frozenset[str] = frozenset(
    {".seal/manifest.dsse", ".seal/manifest.dsse.tsr", ".seal/log-entry.json"}
)

#: ``nova verify --strict`` claim: the capsule holds files the seal does not cover.
FILES_NOT_COVERED = "files-not-covered"


@dataclass(frozen=True)
class CapsuleBinding:
    """ADR-0251: is the seal bound to *this* directory?

    ``manifest_present`` / ``digests_present`` False means the check could not
    run (no manifest file and none named by the seal; sealed before
    ``evidence_digests``) — reported as NOT PRESENT, never as passed and never as
    failed (ADR-0251 §4).

    ``manifest_name`` is the manifest file the seal was made over (or, when the
    seal names none, the one compared). ``unsealed_manifests`` are other
    manifest-named files (``capsule.yaml`` / ``capsule.json``) that disagree with
    the signed payload, and ``unsealed_refs`` files a signed ``*_ref`` names that
    the seal does not cover: readers take both as capsule content, so each fails —
    unlike ``unlisted`` derived artifacts, which are reported only (§5).
    """

    manifest_present: bool = False
    manifest_ok: bool = False
    differing_keys: tuple[str, ...] = ()
    digests_present: bool = False
    digests_ok: bool = False
    mismatched: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    unlisted: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    manifest_name: str = "capsule.yaml"
    unsealed_manifests: tuple[str, ...] = ()
    unsealed_refs: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    #: ``(path, sealed "sha256:<hex>")`` for each ``mismatched`` file the seal
    #: holds a digest string for.
    sealed_digests: tuple[tuple[str, str], ...] = ()

    @property
    def ok(self) -> bool:
        """False when any check that ran failed; absent checks do not fail."""
        manifest = self.manifest_ok or not self.manifest_present
        digests = self.digests_ok or not self.digests_present
        return (
            manifest
            and digests
            and not self.errors
            and not self.unsealed_manifests
            and not self.unsealed_refs
        )

    def failure_reasons(self, *, quote_free_text: bool = True) -> list[str]:
        """One human-readable line per failed binding check.

        *quote_free_text* False repeats no key, file name or value of a manifest
        that is not one of NovaFabric's own names."""
        reasons = list(self.errors)
        if self.manifest_present and not self.manifest_ok:
            if self.differing_keys:
                keys = self.differing_keys
                reasons.append(
                    f"{self.manifest_name} disagrees with the signed payload: "
                    + ", ".join(keys if quote_free_text else map(own_field, keys))
                )
            elif not self.errors:
                reasons.append(f"{self.manifest_name} does not match the signed payload")
        reasons.extend(self.reasons)
        for what, paths in (
            ("modified after sealing", self.mismatched),
            ("missing", self.missing),
        ):
            reasons.extend(
                f"evidence file {what}: {p if quote_free_text else own_file(p)}" for p in paths
            )
        # Plain ``str`` only: a caller may write these to a format that takes no subclass.
        return [str(r) if quote_free_text else plain_line(r) for r in reasons]


@dataclass(frozen=True)
class AnchorCheck:
    """Outcome of a chain check against verifier-supplied anchors (signer or TSA).

    ``revocation`` is the raw ``RevocationCheckResult`` (or None); ``anchor`` is
    the bundle certificate a signer chain ended at, which decides
    ``local-ca-pinned`` vs ``ca-anchored`` (ADR-0301).
    """

    ok: bool
    reason: str
    revocation: Any = None
    anchor: Any = None
    gen_time: str | None = None
    signer_subject: str | None = None
    chain_subjects: tuple[str, ...] = ()
    #: ISO time a signer chain was validated at, when that was a trusted timestamp's
    #: genTime rather than the time of verification (ADR-0327). ``None`` means "now".
    validated_at: str | None = None


@dataclass
class CapsuleVerification:
    """Everything ``nova verify <capsule-dir>`` establishes about one capsule."""

    capsule_dir: Path
    result: VerificationResult
    binding: CapsuleBinding
    log_entry_capsule_id: str = ""
    derived_capsule_id: str = ""
    chain_check: AnchorCheck | None = None
    tsa_check: AnchorCheck | None = None
    # Capsule files that could not be read safely (a linked or special
    # ``.seal/manifest.dsse``): each one fails the verification.
    errors: list[str] = field(default_factory=list)
    # ``metadata.capture_tampered`` from the *signed* manifest: the recorded
    # workload replaced capsule paths with links or special files during
    # capture. The seal still binds the capsule (it signs that record), but the
    # evidence is incomplete, so the capsule does not verify.
    capture_tampered: str | None = None
    # Symlinks, FIFOs, sockets and devices found anywhere in the directory now,
    # as ``"<rel> (<kind>)"``. NovaFabric never writes one, so each was planted
    # (during capture past the sweep, or after sealing). None is followed; each
    # fails the verification.
    special_entries: tuple[str, ...] = ()
    # ``metadata.capture_incomplete`` in the signed manifest or in capsule.yaml:
    # the capture stopped part way, so the capsule does not verify even where
    # the seal over what was written does (:attr:`seal_valid`).
    capture_incomplete: bool = False

    @property
    def capsule_id_ok(self) -> bool:
        """The log entry's ``capsule_id`` equals the hash of the signed payload."""
        return not (
            self.derived_capsule_id
            and self.log_entry_capsule_id
            and self.derived_capsule_id != self.log_entry_capsule_id
        )

    @property
    def chain_ok(self) -> bool:
        return self.chain_check is None or self.chain_check.ok

    @property
    def tsa_ok(self) -> bool:
        return self.tsa_check is None or self.tsa_check.ok

    @property
    def seal_binds_capsule(self) -> bool:
        """The signature verifies, is over *this* directory, and its signer passed
        every chain check that was asked for. The radar's Signature axis."""
        return (
            self.result.signature_ok
            and self.result.certificate_bound
            and self.binding.ok
            and self.capsule_id_ok
            and self.chain_ok
            and self.result.signing_intent_status != "mismatch"
            and not self.errors
        )

    @property
    def valid(self) -> bool:
        """The overall verdict ``nova verify`` exits on (0 when True, 1 when False)."""
        return self.seal_valid and not self.capture_incomplete

    @property
    def seal_valid(self) -> bool:
        """:attr:`valid` without the question of whether the capture finished.

        What the exports and evidence checks act on: they ask whether the files are
        the ones that were sealed. ``nova assure`` reports incompleteness itself.
        """
        return (
            self.result.valid
            and self.binding.ok
            and self.capsule_id_ok
            and self.chain_ok
            and self.tsa_ok
            and not self.errors
            and self.capture_tampered is None
            and not self.special_entries
        )

    def strict_claims(self) -> list[str]:
        """What ``nova verify --strict`` fails on for this capsule.

        The unanchored claims of the seal, plus :data:`FILES_NOT_COVERED` when the
        capsule holds a file the seal does not cover, or the seal names no file.
        """
        claims = unanchored_claims(self.result)
        if self.binding.unlisted or not self.binding.digests_present:
            claims.append(FILES_NOT_COVERED)
        return claims

    def all_errors(self, *, quote_free_text: bool = True) -> list[str]:
        """Every failure reason, NovaSeal's first, then binding, id and chains.

        *quote_free_text* False leaves out the free text of the capsule, for a
        caller that returns no capsule content: the recorded tamper note, a
        ``log-entry.json`` id that is not a SHA-256, a planted link or special file
        whose name is not in the form of a name, and what
        :meth:`CapsuleBinding.failure_reasons` leaves out."""
        errors = list(self.result.errors)
        errors.extend(self.binding.failure_reasons(quote_free_text=quote_free_text))
        if not self.capsule_id_ok:
            claimed = self.log_entry_capsule_id
            if not quote_free_text and not SHA256_HEX.fullmatch(str(claimed)):
                claimed = "(not a SHA-256 digest)"
            errors.append(
                f"log-entry.json capsule_id {claimed} does not match "
                f"the signed payload ({self.derived_capsule_id})"
            )
        if self.chain_check is not None and not self.chain_check.ok:
            errors.append(f"signer certificate chain: {self.chain_check.reason}")
        if self.tsa_check is not None and not self.tsa_check.ok:
            errors.append(f"TSA certificate chain: {self.tsa_check.reason}")
        errors.extend(self.errors)
        if self.capture_tampered is not None:
            errors.append(
                capture_tampered_error(self.capture_tampered if quote_free_text else None)
            )
        special = self.special_entries
        if not quote_free_text:  # "<rel> (<kind>)": a planted entry can have any name
            special = tuple(
                f"{rel if is_name_path(rel) else UNNAMED_FILE} ({kind}"
                for rel, _, kind in (entry.rpartition(" (") for entry in special)
            )
        errors.extend(special_entry_errors(special))
        if self.capture_incomplete:
            errors.append(incomplete_capsule_message("marker"))
        return errors


def capture_tampered_error(summary: str | None) -> str:
    """The verification error for a capsule whose capture recorded tampering.

    *summary* is the recorded note; ``None`` leaves it out."""
    note = "" if summary is None else f": {visible(summary)}"
    return (
        f"capture recorded tampering by the workload (metadata.capture_tampered{note}); "
        "the paths were never followed, but the evidence is incomplete"
    )


#: Most planted entries named one by one; the count is always given.
_MAX_SPECIAL_REPORTED = 20


def special_entry_errors(entries: tuple[str, ...]) -> list[str]:
    """One verification error per planted link or special file (bounded)."""
    errors = [
        f"{entry} is inside the capsule: NovaFabric never writes a symlink, FIFO, "
        "socket or device, so it was planted (never followed)"
        for entry in entries[:_MAX_SPECIAL_REPORTED]
    ]
    if len(entries) > _MAX_SPECIAL_REPORTED:
        errors.append(
            f"and {len(entries) - _MAX_SPECIAL_REPORTED} more planted link(s) or "
            f"special file(s) ({len(entries)} in total)"
        )
    return errors


def capsule_special_entries(capsule_dir: Path) -> tuple[str, ...]:
    """Every symlink / FIFO / socket / device under *capsule_dir* as ``"<rel> (<kind>)"``."""
    return tuple(f"{rel} ({kind})" for rel, kind in find_capsule_special_entries(capsule_dir))


def signed_capture_tampered(dsse_bytes: bytes) -> str | None:
    """``metadata.capture_tampered`` of the signed manifest, or None."""
    if not dsse_bytes:
        return None
    signed, _error = _signed_manifest(dsse_bytes)
    metadata = signed.get("metadata") if signed is not None else None
    value = metadata.get("capture_tampered") if isinstance(metadata, dict) else None
    return str(value) if value else None


def signed_capture_incomplete(dsse_bytes: bytes) -> bool:
    """True when the signed manifest in *dsse_bytes* carries the in-progress marker."""
    signed, _ = _signed_manifest(dsse_bytes)
    return capture_incomplete_note(signed) is not None


def _capture_incomplete(capsule_dir: Path, dsse_bytes: bytes) -> bool:
    """True when the signed manifest, or ``capsule.yaml``, carries the in-progress marker."""
    return signed_capture_incomplete(dsse_bytes) or manifest_marks_incomplete(capsule_dir)


#: The envelope whose signature was checked is not the one that was there just before.
SEAL_CHANGED_ERROR = "manifest.dsse changed while it was being verified; verify again"


def derive_capsule_id(dsse_bytes: bytes) -> str:
    """SHA-256 of the DSSE payload — the capsule_id, recomputed rather than read.

    ADR-0251 §2: an identifier read from ``log-entry.json``, a file inside the
    capsule an attacker can rewrite, and never checked is a suggestion.
    """
    if not dsse_bytes:
        return ""
    try:
        return hashlib.sha256(extract_payload(dsse_bytes)).hexdigest()
    except Exception:  # noqa: BLE001 — an undecodable envelope has no derivable id
        return ""


def _log_entry_capsule_id(capsule_dir: Path) -> str:
    try:
        entry = json.loads(
            read_capsule_file(
                capsule_dir,
                ".seal/log-entry.json",
                operation=_OPERATION,
                max_bytes=_MAX_LOG_ENTRY_BYTES,
            )
        )
        value = entry.get("entry", {}).get("capsule_id", "")
    except (OSError, ValueError, RecursionError, AttributeError, CapsuleEntryError):
        # RecursionError: nested deeper than the decoder allows (verify_capsule
        # raises nothing for a malformed capsule).
        return ""
    return value if isinstance(value, str) else ""


def _signed_manifest(dsse_bytes: bytes) -> tuple[dict[str, Any] | None, str | None]:
    try:
        signed = json.loads(extract_payload(dsse_bytes))
    except Exception as exc:  # noqa: BLE001 — reported, never raised
        return None, f"Cannot decode signed payload: {exc}"
    if not isinstance(signed, dict):
        return None, "Signed payload is not a manifest object"
    return signed, None


@dataclass(frozen=True)
class _ManifestCheck:
    """Outcome of comparing one manifest-named file with the signed payload."""

    name: str
    exists: bool
    differing: tuple[str, ...] = ()
    error: str | None = None

    @property
    def matches(self) -> bool:
        return self.exists and self.error is None and not self.differing


def _compare_manifest_file(capsule_dir: Path, name: str, signed: dict[str, Any]) -> _ManifestCheck:
    """Compare manifest file *name* structurally with the signed payload (ADR-0251 §2)."""
    if not entry_exists(capsule_dir, name):
        return _ManifestCheck(name, exists=False)
    import yaml  # noqa: PLC0415

    try:
        # No link is followed: a linked manifest is reported, never compared with
        # the target's contents (R6).
        on_disk = parse_manifest_bytes(
            name,
            read_capsule_file(
                capsule_dir, name, operation=_OPERATION, max_bytes=_MAX_MANIFEST_BYTES
            ),
            unique_keys=True,
        )
    except (OSError, ValueError, yaml.YAMLError, CapsuleEntryError) as exc:
        return _ManifestCheck(name, exists=True, error=f"Cannot read {name}: {exc}")
    if not isinstance(on_disk, dict):
        if on_disk is None:
            return _ManifestCheck(name, exists=True, error=f"{name} is empty")
        return _ManifestCheck(name, exists=True, error=f"{name} did not parse as a mapping")
    # ``_novaseal`` is seal metadata bound into the signed payload (ADR-0309);
    # it is never part of a manifest file.
    differing = tuple(
        sorted(
            k
            for k in (set(signed) | set(on_disk)) - {SEAL_METADATA_KEY}
            if signed.get(k) != on_disk.get(k)
        )
    )
    return _ManifestCheck(name, exists=True, differing=differing)


@dataclass(frozen=True)
class _ManifestBinding:
    present: bool = False
    ok: bool = False
    name: str = MANIFEST_NAMES[0]
    differing: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    unsealed: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    #: Manifest-named files the binding accounted for (never "unlisted").
    handled: frozenset[str] = frozenset()


def _manifest_binding(
    capsule_dir: Path, signed: dict[str, Any], digests: dict[str, Any] | None
) -> _ManifestBinding:
    """Bind the capsule's manifest files to the signed payload (ADR-0251 §2).

    The manifest the seal was made over (:func:`sealed_manifest_name`) must exist
    and equal the payload; missing, it fails. Any *other* manifest-named file must
    either be an evidence file the digest map covers or equal the payload too:
    readers accept ``capsule.json`` as a manifest, so an unsealed one that differs
    is a substituted manifest, never a harmless "unlisted" addition.
    """
    carrier = sealed_manifest_name(signed)
    checks = {name: _compare_manifest_file(capsule_dir, name, signed) for name in MANIFEST_NAMES}
    covered = set(digests) if digests else set()
    handled = frozenset(n for n, c in checks.items() if c.exists and n not in covered)

    if carrier is not None and carrier not in MANIFEST_NAMES:
        return _ManifestBinding(
            present=True,
            name=carrier,
            errors=(
                Reason(
                    f"the seal names an unknown manifest file {quoted(carrier, FILE_NAME)}",
                    "the seal names an unknown manifest file",
                ),
            ),
            handled=handled,
        )
    primary = carrier or next((n for n in MANIFEST_NAMES if checks[n].exists), None)
    unsealed: list[str] = []
    reasons: list[str] = []
    for name, check in checks.items():
        if name == primary or not check.exists or name in covered or check.matches:
            continue
        unsealed.append(name)
        line = f"{name} is a manifest file the seal does not cover ({{}})"
        differs = "disagrees with the signed payload: "
        detail = check.error or differs + ", ".join(check.differing)
        plain = check.error or differs + ", ".join(map(own_field, check.differing))
        reasons.append(Reason(line.format(detail), line.format(plain)))

    if primary is None:
        # Not every sealed directory is a run capsule — the object capsule store
        # seals a single-field manifest with no file. Absent, not failed.
        return _ManifestBinding(handled=handled)
    check = checks[primary]
    if not check.exists:
        errors: tuple[str, ...] = (f"{primary} is missing: the seal was made over it",)
    else:
        errors = (check.error,) if check.error else ()
    return _ManifestBinding(
        present=True,
        ok=check.matches,
        name=primary,
        differing=check.differing,
        errors=errors,
        unsealed=tuple(unsealed),
        reasons=tuple(reasons),
        handled=handled,
    )


def _ref_target(value: object) -> str | None:
    """A signed ``*_ref`` value as a safe capsule-relative path, or None."""
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    parts = PurePosixPath(value).parts
    if not parts or PurePosixPath(value).is_absolute() or ".." in parts or parts[0] == ".seal":
        return None
    return PurePosixPath(*parts).as_posix()


def _unsealed_refs(
    capsule_dir: Path, signed: dict[str, Any], digests: dict[str, Any]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Files a signed top-level ``*_ref`` names that exist but the seal does not cover.

    The signed manifest says "this capsule's tool calls are ``tool-calls.jsonl``".
    When no such file existed at seal time, one added later is not the evidence
    the signer vouched for, yet every reader would take it as that evidence.
    """
    unsealed: list[str] = []
    reasons: list[str] = []
    for key in sorted(signed):
        target = _ref_target(signed[key]) if key.endswith("_ref") else None
        if target is None or target in digests or target in MANIFEST_NAMES:
            continue
        if entry_exists(capsule_dir, target) and target not in unsealed:
            unsealed.append(target)
            line = (
                "{} is named by the signed manifest ({}) but was not covered "
                "by the seal: it was added after sealing"
            )
            reasons.append(
                Reason(line.format(target, key), line.format(own_file(target), own_field(key)))
            )
    return tuple(unsealed), tuple(reasons)


def unsealed_substitutes(capsule_dir: Path, dsse_bytes: bytes) -> tuple[str, ...]:
    """Files a sealed capsule's readers would trust that its seal does not cover.

    The manifest-named files that disagree with the signed payload plus the
    targets of signed ``*_ref`` fields added after sealing — the two failure
    classes of :func:`capsule_binding` that substitute capsule content. Cheaper
    than the full binding: no evidence file is hashed. Empty for an envelope that
    does not decode (the full verifier reports that).
    """
    signed, _error = _signed_manifest(dsse_bytes)
    if signed is None:
        return ()
    raw = signed.get("evidence_digests")
    digests = raw if isinstance(raw, dict) else None
    manifests = _manifest_binding(capsule_dir, signed, digests).unsealed
    refs = _unsealed_refs(capsule_dir, signed, digests)[0] if digests is not None else ()
    return manifests + refs


def _regular_files(capsule_dir: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(files, errors)``: every regular file under *capsule_dir*, links excluded.

    A directory that cannot be listed (or whose entries cannot be read) hides added
    files and planted links, so each is an error: ``Path.rglob`` skips it silently,
    which read as "every file is covered by the seal".
    """
    files: list[str] = []
    unread: set[str] = set()
    try:
        for rel, mode in walk_capsule_modes(
            capsule_dir,
            operation="seal verification",
            unlisted=lambda directory, _exc: unread.add(directory or "."),
        ):
            if stat.S_ISREG(mode):
                files.append(rel)
    except CapsuleRootChangedError:
        unread.add(".")  # held for this request, and no longer that directory
    errors = tuple(
        f"cannot list the directory {visible(path)!r}: "
        "files added to it were not checked against the seal"
        for path in sorted(unread)[:_MAX_SPECIAL_REPORTED]
    )
    return tuple(files), errors


def evidence_file_differences(
    capsule_dir: Path, digests: dict[str, Any]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(changed, missing)``: the files of *digests* that are not the bytes it records.

    *digests* is an ``evidence_digests`` map. A file that cannot be read counts as changed.
    """
    mismatched: list[str] = []
    missing: list[str] = []
    for rel, expected in sorted(digests.items()):
        try:
            actual = _file_digest(capsule_dir, rel)
        except FileNotFoundError:
            missing.append(rel)
            continue
        except (OSError, ValueError, CapsuleEntryError):
            # A link, special file or unsafe name is never followed: whatever it
            # points at is not the bytes that were signed.
            mismatched.append(rel)
            continue
        if not isinstance(expected, dict) or actual != expected.get("sha256"):
            mismatched.append(rel)
    return tuple(mismatched), tuple(missing)


def refs_added_after_digests(
    capsule_dir: Path, manifest: dict[str, Any], digests: dict[str, Any]
) -> tuple[str, ...]:
    """Files a ``*_ref`` of *manifest* names that exist and *digests* does not list."""
    return _unsealed_refs(capsule_dir, manifest, digests)[0]


def capsule_binding(capsule_dir: Path, dsse_bytes: bytes) -> CapsuleBinding:
    """Check that *capsule_dir* is the directory the seal was made over (ADR-0251).

    Never raises: an unreadable envelope degrades to an error line, an absent
    check to NOT PRESENT.
    """
    if not dsse_bytes:
        return CapsuleBinding()
    signed, error = _signed_manifest(dsse_bytes)
    if signed is None:
        return CapsuleBinding(errors=(error or "Cannot decode signed payload",))

    digests = signed.get("evidence_digests")
    manifest = _manifest_binding(
        capsule_dir, signed, digests if isinstance(digests, dict) else None
    )
    files, walk_errors = _regular_files(capsule_dir)
    if not isinstance(digests, dict):  # sealed before ADR-0251 — NOT PRESENT
        return CapsuleBinding(
            manifest_present=manifest.present,
            manifest_ok=manifest.ok,
            differing_keys=manifest.differing,
            errors=manifest.errors + walk_errors,
            manifest_name=manifest.name,
            unsealed_manifests=manifest.unsealed,
            reasons=manifest.reasons,
        )

    unsealed_refs, ref_reasons = _unsealed_refs(capsule_dir, signed, digests)
    not_unlisted = {".seal", *SEAL_MEMBERS, *manifest.handled, *unsealed_refs}
    on_disk_files = {rel for rel in files if rel not in not_unlisted}
    mismatched, missing = evidence_file_differences(capsule_dir, digests)
    return CapsuleBinding(
        manifest_present=manifest.present,
        manifest_ok=manifest.ok,
        differing_keys=manifest.differing,
        digests_present=True,
        digests_ok=not mismatched and not missing,
        mismatched=mismatched,
        missing=missing,
        sealed_digests=tuple(
            (rel, entry["sha256"])
            for rel in mismatched
            if isinstance(entry := digests.get(rel), dict)
            and isinstance(entry.get("sha256"), str)
        ),
        # Derived files added after sealing are legitimate (`nova export-c2pa`
        # writes one): reported, never fatal (ADR-0251 §5). A manifest-named file
        # or a signed ref's target is never one of them — those fail above.
        unlisted=tuple(sorted(on_disk_files - set(digests))),
        errors=manifest.errors + walk_errors,
        manifest_name=manifest.name,
        unsealed_manifests=manifest.unsealed,
        unsealed_refs=unsealed_refs,
        reasons=manifest.reasons + ref_reasons,
    )


def capsule_digest_binding(capsule_dir: Path) -> CapsuleBinding | None:
    """:func:`capsule_binding` of the capsule's own envelope; None when unsealed.

    No signature, signer or log check: a match says the files are the ones the
    envelope names, not that the envelope is genuine (use :func:`verify_capsule`).
    Anything present at ``.seal`` that cannot be read is a failed binding, never
    "unsealed". Never raises.
    """
    try:
        mode = os.lstat(capsule_dir / ".seal").st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return CapsuleBinding(errors=("the seal cannot be read",))
    if not stat.S_ISDIR(mode):
        return CapsuleBinding(errors=(".seal is not a directory",))
    try:
        dsse_bytes = read_capsule_file(
            capsule_dir,
            ".seal/manifest.dsse",
            operation=_OPERATION,
            max_bytes=_MAX_ENVELOPE_BYTES,
        )
    except FileNotFoundError:
        return CapsuleBinding(errors=(".seal holds no manifest.dsse",))
    except (CapsuleEntryError, OSError) as exc:
        return CapsuleBinding(errors=(f"manifest.dsse not read: {exc}",))
    if not dsse_bytes:
        return CapsuleBinding(errors=("manifest.dsse is empty",))
    try:
        return capsule_binding(capsule_dir, dsse_bytes)
    except Exception as exc:  # noqa: BLE001 — an unfinished comparison is not a match
        return CapsuleBinding(errors=(f"the digests could not be compared: {exc}",))


def files_not_covered(binding: CapsuleBinding) -> frozenset[str]:
    """Files *binding* shows the seal does not cover: added or changed since sealing.

    Added (whether or not a signed ``*_ref`` names it) or modified. Empty for a
    seal made before per-file digests, which names no file at all.
    """
    return frozenset((*binding.unlisted, *binding.unsealed_refs, *binding.mismatched))


#: What an export records about a seal made before per-file digests: it is still
#: accepted, and no record of it may read as fully sealed.
PRE_DIGEST_SEAL_NOTE = (
    "files not individually covered by the seal (seal predates per-file digests)"
)
#: What an export records when the operator waived an uncovered redaction proof: the
#: check is skipped, and nothing is attested about the proof.
PROOF_NOT_COVERED_REASON = "redaction proof is not covered by the seal"
SKIPPED_UNSAFE = "skipped (unsafe)"


def uncovered_files(capsule_dir: Path) -> tuple[str, ...]:
    """The files of *capsule_dir* its seal does not cover, sorted.

    Empty for an unsealed capsule, and for a seal that names no file (made before
    per-file digests, or broken): those are reported as such, not as a list.
    """
    binding = capsule_digest_binding(capsule_dir)
    return () if binding is None else tuple(sorted(files_not_covered(binding)))


def named_files(files: Sequence[str], limit: int = 10) -> str:
    """``(N): a, b, c (+K more)`` for a message about files."""
    more = f" (+{len(files) - limit} more)" if len(files) > limit else ""
    return f"({len(files)}): {', '.join(files[:limit])}{more}"


def seal_is_broken(binding: CapsuleBinding) -> bool:
    """No digest list and the comparison failed: a broken seal, never an old one.

    Unreadable, empty or garbage envelope, or a manifest that is not the signed one.
    Such a seal covers nothing.
    """
    return not binding.digests_present and not binding.ok


def seal_predates_file_digests(capsule_dir: Path) -> bool:
    """True for a readable seal that names no file digests (made before them)."""
    binding = capsule_digest_binding(capsule_dir)
    return binding is not None and not binding.digests_present and not seal_is_broken(binding)


def redaction_proof_not_covered(capsule_dir: Path) -> bool:
    """True when the capsule's seal does not cover its ``redaction-proof.json``.

    The proof was added, changed or replaced by a link after sealing, or the seal
    is broken: no reader may count it as evidence. False for an unsealed capsule,
    and for a readable seal made before per-file digests. This compares digests;
    it does not verify signatures. Never raises.
    """
    binding = capsule_digest_binding(capsule_dir)
    if binding is None:
        return False
    return (
        seal_is_broken(binding)
        or (capsule_dir / "redaction-proof.json").is_symlink()
        or "redaction-proof.json" in files_not_covered(binding)
    )


def _file_digest(capsule_dir: Path, rel: str) -> str:
    """``sha256:<hex>`` of capsule file *rel*, streamed, following no link."""
    digest = hashlib.sha256()
    with open_capsule_file(capsule_dir, rel, operation=_OPERATION) as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def read_capsule_tsr(tsr_path: Path) -> bytes | None:
    """Read ``manifest.dsse.tsr`` bounded to one byte past the token size limit.

    ``None`` when the file is absent. An oversize file is returned truncated to
    ``MAX_TOKEN_BYTES + 1`` bytes, which the parser then rejects (fail closed).
    """
    from novafabric.trust.novaseal.tsa_token import MAX_TOKEN_BYTES  # noqa: PLC0415

    try:
        return read_capsule_file(
            tsr_path.parent, tsr_path.name, operation=_OPERATION, limit=MAX_TOKEN_BYTES + 1
        )
    except FileNotFoundError:
        return None
    except (CapsuleEntryError, OSError):
        return b""  # linked, special or unreadable: present, so it fails as empty


def _anchor_by_fingerprint(anchors: list[Any], fingerprint: str | None) -> Any:
    from cryptography.hazmat.primitives import hashes  # noqa: PLC0415

    if fingerprint is None:
        return None
    for cert in anchors:
        if "sha256:" + cert.fingerprint(hashes.SHA256()).hex() == fingerprint:
            return cert
    return None


def signer_chain_check(
    dsse_bytes: bytes,
    bundle_path: Path,
    *,
    crl_dir: Path | None = None,
    crl_strict: bool = False,
    validation_time: datetime.datetime | None = None,
) -> AnchorCheck:
    """Bind the DSSE signature to a CA-validated signer certificate (ADR-0055).

    Offline and fail-closed: passes only when a signature entry verifies under
    its own embedded certificate *and* that certificate chains to the bundle.
    With *crl_dir* (ADR-0070 §3) the path is revocation-checked against local
    CRLs, never fetched; an unusable CRL directory fails closed.

    *validation_time* is the instant the chain is validated at (default: now).
    Pass only the genTime of a timestamp token that :func:`tsa_chain_check` has
    verified against the verifier's own TSA anchors (ADR-0327): it proves the
    signature existed then, so a certificate that has expired since still
    verifies. Revocation is evaluated as of that instant; a ``keyCompromise``
    revocation counts whenever it was issued (ADR-0070 §3).
    """
    from novafabric.trust.novaseal.crl import (  # noqa: PLC0415
        CrlStoreError,
        load_crl_directory,
    )
    from novafabric.trust.novaseal.x509_identity import (  # noqa: PLC0415
        X509ChainError,
        load_ca_bundle,
        verify_dsse_signer_chain,
    )

    try:
        anchors = load_ca_bundle(read_regular_bytes(bundle_path))
        store = load_crl_directory(crl_dir) if crl_dir is not None else None
        if store is not None and validation_time is not None:
            # Revocation as of genTime, CRL currency judged now (as the TSA chain does,
            # ADR-0070): judged at genTime, every CRL synced since reads "stale", so a
            # certificateHold in the current CRL would be skipped and --crl-strict would
            # fail every timestamped capsule.
            store = replace(store, freshness_time=datetime.datetime.now(datetime.UTC))
        outcome = verify_dsse_signer_chain(
            dsse_bytes,
            anchors,
            crl_store=store,
            crl_strict=crl_strict,
            validation_time=validation_time,
        )
    except OSError as exc:
        return AnchorCheck(False, f"cannot read CA bundle {bundle_path}: {exc}")
    except (X509ChainError, CrlStoreError) as exc:
        return AnchorCheck(False, str(exc))
    at = validation_time.isoformat() if validation_time is not None else None
    suffix = f" (validated at the trusted timestamp {at})" if at is not None else ""
    if not outcome.valid:
        return AnchorCheck(
            False, outcome.reason + suffix, revocation=outcome.revocation, validated_at=at
        )
    return AnchorCheck(
        True,
        "chain: " + " <- ".join(outcome.chain_subjects) + suffix,
        revocation=outcome.revocation,
        anchor=_anchor_by_fingerprint(anchors, outcome.trust_anchor_fingerprint),
        chain_subjects=tuple(outcome.chain_subjects),
        validated_at=at,
    )


def trusted_signing_time(tsa_check: AnchorCheck | None) -> datetime.datetime | None:
    """The genTime to validate the signer chain at, or ``None`` for "now" (ADR-0327).

    Only a token that passed :func:`tsa_chain_check` counts: its signature, EKU and
    chain verified against the verifier's own TSA anchors, and its message imprint
    is the SHA-256 of ``manifest.dsse``, so it proves this envelope existed at
    genTime. A token checked against nothing, or one that failed, is ignored, and so
    is a genTime later than now.
    """
    if tsa_check is None or not tsa_check.ok or tsa_check.gen_time is None:
        return None
    when = datetime.datetime.fromisoformat(tsa_check.gen_time)
    when = when if when.tzinfo is not None else when.replace(tzinfo=datetime.UTC)
    # A genTime in the future (a skewed or misbehaving TSA) proves nothing about the
    # past and could validate a not-yet-valid certificate: validate now instead.
    return when if when <= datetime.datetime.now(datetime.UTC) else None


def tsa_chain_check(
    token: bytes | None,
    expected_digest: bytes,
    anchor_paths: list[Path],
    *,
    crl_dir: Path | None = None,
    crl_strict: bool = False,
) -> AnchorCheck:
    """Verify an RFC 3161 token's TSA signature, EKU and chain (ADR-0070 §1).

    Only called when TSA anchors were given or configured: the operator then
    asked for a TSA-attested time, so an absent or empty token *fails* — the
    ``.tsr`` is outside the DSSE signature and a deleted one would otherwise be
    indistinguishable from one never requested.
    """
    from novafabric.trust.novaseal.tsa_trust import verify_tsa_trust_chain  # noqa: PLC0415

    try:
        anchors_pem = b"\n".join(read_regular_bytes(p) for p in anchor_paths)
    except OSError as exc:
        return AnchorCheck(False, f"cannot read TSA CA bundle: {exc}")
    if token is None:
        return AnchorCheck(False, _NO_TOKEN_REASON)
    if not token:
        return AnchorCheck(
            False,
            "timestamp token (manifest.dsse.tsr) is empty although TSA trust anchors "
            "are configured",
        )
    outcome = verify_tsa_trust_chain(
        token, anchors_pem, crl_dir, crl_strict=crl_strict, expected_digest=expected_digest
    )
    return AnchorCheck(
        outcome.valid,
        outcome.reason,
        revocation=outcome.revocation,
        gen_time=outcome.gen_time.isoformat() if outcome.gen_time is not None else None,
        signer_subject=outcome.signer_subject,
        chain_subjects=tuple(outcome.chain_subjects),
    )


def _open_logs(profile: Any, trees: MerkleTrees | None = None) -> tuple[Any, list[Any]]:
    """The configured Merkle log and ``previous_merkle_dbs``, only if they exist."""
    from novafabric.trust.novaseal.log_location import is_postgres_dsn  # noqa: PLC0415
    from novafabric.trust.novaseal.merkle import (  # noqa: PLC0415
        MerkleLog,
        open_existing_merkle_log,
    )

    def _open(location: Any) -> Any:
        # A SQLite log is opened mode=ro: verification never migrates or writes
        # it (ADR-0297 S2). A Postgres log is opened as before.
        log = open_existing_merkle_log(location, read_only=not is_postgres_dsn(location))
        if isinstance(log, MerkleLog):
            log.trees = trees
        return log

    if profile is None:
        return None, []
    current = _open(getattr(profile, "merkle_db", None))
    previous = []
    for location in getattr(profile, "previous_merkle_dbs", None) or []:
        opened = _open(location)
        if opened is not None:
            previous.append(opened)
    return current, previous


def _tsa_anchor_paths(profile: Any, tsa_ca_bundle: Path | None) -> list[Path]:
    if tsa_ca_bundle is not None:
        return [tsa_ca_bundle]
    configured = getattr(profile, "tsa_ca_certs", None)
    return [Path(p) for p in configured] if isinstance(configured, list) else []


def verify_capsule(
    capsule_dir: Path,
    profile: Any = None,
    *,
    ca_bundle: Path | None = None,
    crl_dir: Path | None = None,
    crl_strict: bool = False,
    tsa_ca_bundle: Path | None = None,
    trees: MerkleTrees | None = None,
) -> CapsuleVerification:
    """Verify the sealed capsule at *capsule_dir* the way ``nova verify`` does.

    *profile* is the loaded ``novaseal.yaml`` (or None — verification is then
    from the capsule alone, ADR-0297 S2). Explicit arguments override the
    profile's ``ca_bundle`` / ``crl_dir`` / ``crl_strict`` / ``tsa_ca_certs``.
    Never creates a log. Raises nothing for a malformed capsule; every failure
    is in the returned report. *trees* is one object for the capsules of a bulk run,
    which then hash a log once.
    """
    from novafabric.trust.novaseal.identity_trust import (  # noqa: PLC0415
        anchored_identity_trust,
    )

    seal_dir = capsule_dir / ".seal"
    read_errors: list[str] = []
    before = b""
    try:
        before = read_capsule_file(
            capsule_dir,
            ".seal/manifest.dsse",
            operation=_OPERATION,
            max_bytes=_MAX_ENVELOPE_BYTES,
        )
    except FileNotFoundError:
        pass
    except (CapsuleEntryError, OSError):
        # verify_seal_dir reads it again and says why; here it only has to fail.
        read_errors.append("the seal cannot be read")

    merkle_log, previous_logs = _open_logs(profile, trees)
    try:
        result = verify_seal_dir(seal_dir, merkle_log=merkle_log, previous_logs=previous_logs)
    finally:
        for opened in (merkle_log, *previous_logs):
            if opened is not None:
                opened.close()

    # Everything below is about the envelope whose signature was checked: the files, the
    # signer's chain and the timestamp. Of another read, a seal swapped in between would
    # lend its signature to a payload, or its trusted chain to a signer, it does not have.
    dsse_bytes = result.envelope
    derived_capsule_id = derive_capsule_id(dsse_bytes)
    if dsse_bytes != before and not read_errors:
        read_errors.append(SEAL_CHANGED_ERROR)

    chain_bundle = ca_bundle if ca_bundle is not None else getattr(profile, "ca_bundle", None)
    crl_directory = crl_dir if crl_dir is not None else getattr(profile, "crl_dir", None)
    strict_crl = crl_strict or bool(getattr(profile, "crl_strict", False))
    tsa_paths = _tsa_anchor_paths(profile, tsa_ca_bundle)
    tsa_check = (
        tsa_chain_check(
            read_capsule_tsr(seal_dir / "manifest.dsse.tsr"),
            hashlib.sha256(dsse_bytes).digest(),
            tsa_paths,
            crl_dir=crl_directory,
            crl_strict=strict_crl,
        )
        if tsa_paths
        else None
    )
    # ADR-0327: a verified timestamp fixes when the envelope was signed, so the
    # signer chain is validated then, not now; without one it is validated now.
    chain_check = (
        signer_chain_check(
            dsse_bytes,
            Path(chain_bundle),
            crl_dir=crl_directory,
            crl_strict=strict_crl,
            validation_time=trusted_signing_time(tsa_check),
        )
        if chain_bundle is not None
        else None
    )

    # ADR-0301: the signer trust level is what *this verifier* established.
    result.ca_chain_ok = chain_check is not None and chain_check.ok
    # An envelope carrying a certificate not bound to its signing key failed identity
    # verification; a chain that validates through another entry does not undo that.
    if (
        result.signature_ok
        and result.certificate_bound
        and chain_check is not None
        and chain_check.ok
    ):
        result.identity_trust = anchored_identity_trust(chain_check.anchor)
    # Only a TSA chain that reached a verifier anchor makes the time trusted.
    result.timestamp_trust = timestamp_trust_for(
        result.timestamp_ok, tsa_check.ok if tsa_check is not None else None
    )

    special_entries: tuple[str, ...] = ()
    try:
        special_entries = capsule_special_entries(capsule_dir)
    except OSError as exc:  # e.g. a directory that can be listed and not entered
        read_errors.append(f"links and special files not looked for: {exc.strerror}")

    return CapsuleVerification(
        capsule_dir=capsule_dir,
        result=result,
        binding=capsule_binding(capsule_dir, dsse_bytes),
        log_entry_capsule_id=_log_entry_capsule_id(capsule_dir),
        derived_capsule_id=derived_capsule_id,
        chain_check=chain_check,
        tsa_check=tsa_check,
        errors=read_errors,
        capture_tampered=signed_capture_tampered(dsse_bytes),
        special_entries=special_entries,
        capture_incomplete=_capture_incomplete(capsule_dir, dsse_bytes),
    )


def capsule_seal_verifies(capsule_dir: Path) -> bool:
    """True when *capsule_dir* carries a NovaSeal seal that verifies. Never raises.

    The one test every "is this capsule sealed?" evidence check uses: the
    ``.seal/`` signature verifies, the signed manifest binds the files on disk
    (``evidence_digests``) and the capsule id matches — :func:`verify_capsule`
    from the capsule alone, so the signer is self-asserted, never anchored.
    The audit engine, the evidence binding and the safety-case compiler used to
    accept a file named ``seal-bundle.json`` (which nothing writes) instead, so a
    hand-made file counted and a genuine seal did not (review cli-a-03).
    """
    try:
        if not (capsule_dir / ".seal").is_dir():
            return False
        return verify_capsule(capsule_dir).seal_valid
    except Exception:  # noqa: BLE001 — evidence is absent, never a crash
        logger.debug("seal verification failed for %s", capsule_dir, exc_info=True)
        return False


SealStatus = Literal["absent", "valid", "invalid"]


SealCoverage = Literal["absent", "bound", "unbound", "invalid"]


#: Why a seal is not ``bound`` (``SealVerdict.reason``), stable codes for machines.
#: ``absent`` and ``valid`` describe the two non-failure states.
SEAL_REASONS: frozenset[str] = frozenset(
    {
        "absent",  # no .seal at all
        "valid",  # verifies and names every must_cover file
        "seal_is_a_link",  # .seal is a symlink (never followed)
        "seal_not_a_directory",  # .seal is a regular or special file
        "seal_unreadable",  # .seal or a seal file could not be read
        "seal_removed",  # no .seal, the log holds the run's seal and no record explains it
        "signature_invalid",  # the DSSE signature does not verify
        "certificate_not_bound",  # an entry's certificate is not its signing key's
        "evidence_modified",  # a file the seal binds was edited, removed or substituted
        "capsule_id_mismatch",  # log-entry.json names another capsule
        "capture_tampered",  # the capture recorded tampering during the run
        "special_entry",  # a link, FIFO or device inside the capsule
        "log_integrity_failed",  # the transparency-log proof does not verify
        "timestamp_invalid",  # the RFC 3161 token is broken or for other bytes
        "signing_intent_mismatch",  # the unsigned intent label was edited after signing
        "signer_chain_invalid",  # the signer does not chain to the pinned CA bundle
        "timestamp_untrusted",  # pinned TSA anchors: no token, or one they do not vouch for
        "seal_config_unusable",  # the host's NovaSeal configuration cannot be used: not checked
        "verification_error",  # verification raised; not valid by default
        "seal_failed",  # fails for a reason not listed above
        "unbound_files",  # verifies, but a must_cover file is not named by the seal
        "no_evidence_digests",  # verifies, but signs the manifest only (pre-ADR-0251)
    }
)


@dataclass(frozen=True)
class SealVerdict:
    """One verification of a capsule's seal: :data:`SealCoverage` plus why."""

    coverage: SealCoverage
    reason: str
    detail: str = ""
    #: Subject of the signing certificate of a seal that verifies. The signer's own claim,
    #: unless the profile it was verified against pins a CA.
    signer: str | None = field(default=None, compare=False)


def _failure_reason(result: CapsuleVerification) -> str:
    """The first failed check of an invalid verification, as a :data:`SEAL_REASONS` code."""
    if result.errors:
        return "seal_unreadable"
    if not result.result.signature_ok:
        return "signature_invalid"
    if not result.result.certificate_bound:
        return "certificate_not_bound"
    if result.special_entries:
        return "special_entry"
    if result.capture_tampered is not None:
        return "capture_tampered"
    if not result.binding.ok:
        return "evidence_modified"
    if not result.capsule_id_ok:
        return "capsule_id_mismatch"
    if not result.result.log_integrity_ok:
        return "log_integrity_failed"
    if result.result.timestamp_ok is False:
        return "timestamp_invalid"
    if result.result.signing_intent_status == "mismatch":
        return "signing_intent_mismatch"
    if not result.chain_ok:
        return "signer_chain_invalid"
    # What is left of the seal's own verdict is a configured TSA anchor: no token,
    # or one that does not chain to it.
    if not result.tsa_ok or not result.result.valid:
        return "timestamp_untrusted"
    return "seal_failed"


def capsule_seal_verdict(
    capsule_dir: Path,
    *,
    must_cover: Sequence[str] = (),
    profile_loader: Callable[[], Any] | None = None,
    trees: MerkleTrees | None = None,
) -> SealVerdict:
    """:func:`capsule_seal_coverage` with a machine-readable reason. Never raises.

    ``reason`` is one of :data:`SEAL_REASONS`; ``detail`` is the first human-readable
    failure from :meth:`CapsuleVerification.all_errors` (empty when there is none). A
    caller that refuses a capsule, or reports it, names the reason so a reader (or a
    script) can tell an edited evidence file from a broken signature or a substituted
    ``.seal`` without re-running ``nova verify``.

    With *profile_loader*, the capsule is verified against the profile it returns
    (the signer's CA pin included). A profile that cannot be loaded leaves the seal
    unverified, never verified without the pin. *trees* as in :func:`verify_capsule`.
    """
    try:
        mode = os.lstat(capsule_dir / ".seal").st_mode
    except (FileNotFoundError, NotADirectoryError):
        return SealVerdict("absent", "absent")
    except OSError:
        logger.debug("could not lstat %s/.seal", capsule_dir, exc_info=True)
        return SealVerdict("invalid", "seal_unreadable")
    if stat.S_ISLNK(mode):
        return SealVerdict("invalid", "seal_is_a_link")
    if not stat.S_ISDIR(mode):
        return SealVerdict("invalid", "seal_not_a_directory")
    try:
        result = verify_capsule(
            capsule_dir, profile_loader() if profile_loader else None, trees=trees
        )
        if not result.seal_valid:
            errors = result.all_errors()
            return SealVerdict("invalid", _failure_reason(result), errors[0] if errors else "")
        signer = result.result.signer_subject
        unlisted = sorted(set(must_cover) & set(result.binding.unlisted))
        if unlisted:
            return SealVerdict("unbound", "unbound_files", ", ".join(unlisted), signer)
        if must_cover and not result.binding.digests_present:
            return SealVerdict("unbound", "no_evidence_digests", signer=signer)
        return SealVerdict("bound", "valid", signer=signer)
    except Exception:  # noqa: BLE001 — a seal that cannot be verified is not valid
        logger.debug("seal verification failed for %s", capsule_dir, exc_info=True)
        return SealVerdict("invalid", "verification_error")


def seal_status_of(verdict: SealVerdict) -> SealStatus:
    """The :data:`SealStatus` a verdict amounts to: only ``bound`` is ``valid``."""
    if verdict.coverage == "absent":
        return "absent"
    return "valid" if verdict.coverage == "bound" else "invalid"


def capsule_seal_coverage(capsule_dir: Path, *, must_cover: Sequence[str] = ()) -> SealCoverage:
    """One verification of *capsule_dir*'s seal, split four ways. Never raises.

    :func:`capsule_seal_status` folds "valid but does not bind *must_cover*" into
    ``"invalid"``, so a caller that must tell that case from a seal that fails outright
    would have to verify twice, and a capsule edited between the two calls could turn
    an ``"invalid"`` into an ``"unbound"``. This reads the capsule once:

    * ``"absent"``  — as :func:`capsule_seal_status`;
    * ``"invalid"`` — a seal that fails verification, is not a real directory, or
      cannot be read;
    * ``"unbound"`` — the seal verifies but does not name every *must_cover* file (it
      has no ``evidence_digests``, or a digested file was added after sealing);
    * ``"bound"``   — the seal verifies and names every *must_cover* file (always, when
      *must_cover* is empty).

    :func:`capsule_seal_verdict` gives the same answer plus the reason.
    """
    return capsule_seal_verdict(capsule_dir, must_cover=must_cover).coverage


def capsule_seal_status(capsule_dir: Path, *, must_cover: Sequence[str] = ()) -> SealStatus:
    """Tell an unsealed capsule apart from one whose seal is broken. Never raises.

    :func:`capsule_seal_verifies` answers False for both, which is right for a
    check that only counts positive evidence, and wrong for an exporter that
    would otherwise label a tampered capsule "unsealed" and still attach a fresh
    digest of the edited bytes. A broken seal is evidence of
    tampering, so a caller that must fail closed uses this instead:

    * ``"absent"`` — nothing named ``.seal`` exists in *capsule_dir* (or
      *capsule_dir* itself does not exist; the caller reports that separately);
    * ``"valid"`` — ``.seal/`` is a real directory and :func:`verify_capsule`
      (from the capsule alone, no anchors) reports the capsule valid;
    * ``"invalid"`` — anything else named ``.seal``: a symlink (never followed,
      whatever it points at), a regular or special file, an unreadable entry, or a
      directory whose seal fails verification.

    *must_cover* names capsule-relative files a caller is about to digest under the
    seal's name. A file that is on disk but not named by the seal is "unlisted"
    (ADR-0251 §5: reported, never fatal, for derived artifacts) — but a caller that
    hashes it into a reference carrying the seal path would be vouching for bytes the
    seal never saw. If any *must_cover* file is unlisted the status is ``"invalid"``.

    A seal made before ADR-0251 carries no ``evidence_digests`` at all: it signs the
    manifest only, so nothing it holds can tell an untouched stream from an edited or
    injected one, and :func:`verify_capsule` stays valid either way. When *must_cover*
    is given such a seal cannot vouch for any of those files, so the status is
    ``"invalid"`` rather than a seal path attached to digested but unbound bytes.
    """
    # a seal that verifies but leaves a *must_cover* file unbound is not valid for the caller
    return seal_status_of(capsule_seal_verdict(capsule_dir, must_cover=must_cover))
