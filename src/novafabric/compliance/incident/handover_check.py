"""The recipient's side of an incident handover: are these its files, and what does it say?

Everything here works on a statement whose signature was already verified. The signature
says who wrote the statement, not that it is well formed or honest: every value is
treated as somebody's text, and the limits printed are this module's, not the statement's.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from novafabric._oneline import visible
from novafabric.compliance.incident.approval_record import ApprovalRecordError, read_approval
from novafabric.compliance.incident.handover import (
    APPROVALS_DO_NOT_PROVE,
    BUNDLE_SIGNER,
    CAUSE_DOES_NOT_PROVE,
    DOES_NOT_PROVE,
    LINKS_DO_NOT_PROVE,
    OPERATOR,
    PREDICATE_HANDOVER,
    CauseBasis,
    HandoverError,
    names_evidence,
)
from novafabric.evidence.signing import signing_key_id

_SHA256 = re.compile(r"[0-9a-f]{64}")
_NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)
#: A named pipe must not block the check.
_OPEN = os.O_RDONLY | _NO_FOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


class FileStatus(str, Enum):
    MATCH = "match"
    CHANGED = "changed"
    MISSING = "missing"
    NOT_NAMED = "not named"
    LINK = "link"
    UNREADABLE = "unreadable"
    INVALID = "invalid"


@dataclass(frozen=True)
class FileResult:
    name: str
    status: FileStatus
    detail: str

    @property
    def ok(self) -> bool:
        return self.status is FileStatus.MATCH


def is_handover(statement: object) -> bool:
    return isinstance(statement, dict) and statement.get("predicateType") == PREDICATE_HANDOVER


def named_files(statement: dict[str, Any]) -> list[tuple[str, str]]:
    """``(name, sha256)`` of every file the handover names.

    Raises:
        HandoverError: the list cannot be read, so no file can be compared with it.
    """
    subjects = statement.get("subject")
    if not isinstance(subjects, list):
        raise HandoverError("the handover's list of files is malformed")
    named = []
    for subject in map(_mapping, subjects):
        sha256 = _mapping(subject.get("digest")).get("sha256")
        if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
            raise HandoverError("the handover's list of files is malformed")
        named.append((str(subject.get("name")), sha256))
    return named


def _read(path: Path) -> str | FileResult:
    """The SHA-256 of a regular file, or why it is not read. A link is never followed."""
    try:
        if path.is_symlink():  # where the system has no O_NOFOLLOW
            raise OSError(errno.ELOOP, "link")
        with os.fdopen(os.open(path, _OPEN), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return FileResult(path.name, FileStatus.UNREADABLE, "not a regular file")
            digest = hashlib.sha256()
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
            return digest.hexdigest()
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return FileResult(path.name, FileStatus.LINK, "a symbolic link is not followed")
        if exc.errno == errno.ENOENT:
            return FileResult(path.name, FileStatus.MISSING, "no such file")
        return FileResult(path.name, FileStatus.UNREADABLE, exc.strerror or type(exc).__name__)


def check_files(statement: dict[str, Any], paths: Sequence[Path]) -> list[FileResult]:
    """Compare *paths* with the files the handover names: each one, and no other.

    The digest decides. A file that was only renamed is still the one the signer named.

    Raises:
        HandoverError: the list of files cannot be read, or the handover describes a bundle
            that is not in it: "all of them" would then leave that one out in silence.
    """
    left = named_files(statement)
    names = {name for name, _ in left}
    for told in map(_mapping, _items(_mapping(statement.get("predicate")).get("bundles"))):
        if told and str(told.get("name")) not in names:
            raise HandoverError(
                "the handover describes a bundle that is not in its list of files: "
                + visible(str(told.get("name")))
            )
    signed = {sha256 for _, sha256 in left}
    read = [(path.name, _read(path)) for path in paths]
    results: dict[int, FileResult] = {}

    def take(entry: tuple[str, str] | None) -> bool:
        if entry is None:
            return False
        left.remove(entry)
        return True

    # Exact matches first, so a renamed copy never takes the place of the file itself.
    for i, (name, digest) in enumerate(read):
        if isinstance(digest, str) and (name, digest) in left:
            left.remove((name, digest))
            results[i] = FileResult(name, FileStatus.MATCH, "the file the signer named")
    for i, (name, digest) in enumerate(read):
        entry = next((e for e in left if i not in results and e[1] == digest), None)
        if entry is not None and take(entry):
            results[i] = FileResult(
                name, FileStatus.MATCH, f"the file the signer named {visible(entry[0])}"
            )
    for i, (name, digest) in enumerate(read):
        if i in results:
            continue
        same_name = take(next((e for e in left if e[0] == name), None))
        if isinstance(digest, FileResult):
            results[i] = digest
        elif same_name:
            results[i] = FileResult(
                name, FileStatus.CHANGED, "its content is not what the signer named"
            )
        elif digest in signed:
            results[i] = FileResult(name, FileStatus.NOT_NAMED, "given more often than named")
        else:
            results[i] = FileResult(
                name,
                FileStatus.NOT_NAMED,
                "not in this handover: added later, or a bundle of another incident",
            )
    missing = [
        FileResult(name, FileStatus.MISSING, "named by the signer and not given")
        for name, _ in left
    ]
    return [results[i] for i in range(len(read))] + missing


#: What an approval file says for itself, compared with what the handover says of it.
_APPROVAL_FACTS = ("decision", "signed_at", "proposal_sha256", "approver_fingerprint")
#: Link kinds a reader could take for somebody's signature.
_UNSIGNED_KINDS = ("approval", "decision")


def link_limit(kind: object) -> str:
    """What to add to a link of this kind: nothing shows that an approver signed it."""
    return "; no approver signed this link" if kind in _UNSIGNED_KINDS else ""


def check_approvals(statement: dict[str, Any], paths: Sequence[Path]) -> list[FileResult]:
    """Compare *paths* with the approvals the handover names and verify each signature.

    The signature is checked here, under the recipient's own promotion trust root, so a
    pass does not rest on the handover signer's word.

    Raises:
        HandoverError: the handover's list of approvals cannot be read.
    """
    entries = [
        _mapping(e) for e in _items(_mapping(statement.get("predicate")).get("approvals"))
    ]
    named = {
        "subject": [
            {"name": e.get("name"), "digest": {"sha256": e.get("sha256")}} for e in entries
        ]
    }
    results = check_files(named, paths)
    for i, path in enumerate(paths):
        if results[i].status is FileStatus.NOT_NAMED:
            results[i] = FileResult(
                results[i].name, FileStatus.NOT_NAMED, "not an approval this handover names"
            )
        elif results[i].ok:
            results[i] = _check_approval(path, entries)
    return results


def _check_approval(path: Path, entries: Sequence[dict[str, Any]]) -> FileResult:
    try:
        record = read_approval(path)
    except ApprovalRecordError as exc:
        return FileResult(path.name, FileStatus.INVALID, visible(str(exc)))
    told = [e for e in entries if e.get("sha256") == record.sha256]
    if not told:  # the file changed while it was read
        return FileResult(path.name, FileStatus.CHANGED, "its content is not what was named")
    wrong = sorted(
        {key for e in told for key in _APPROVAL_FACTS if e.get(key) != getattr(record, key)}
    )
    if wrong:
        return FileResult(
            path.name,
            FileStatus.CHANGED,
            f"the handover says something else of its {', '.join(wrong)}",
        )
    checked = (
        "signature valid; the certificate chains to your promote trust root"
        if record.signer_trust == "anchored"
        else "signature matches the certificate in the file; nothing checked who holds that key"
    )
    return FileResult(path.name, FileStatus.MATCH, checked)


# ── The report ────────────────────────────────────────────────────────────

_WHO = {OPERATOR: "the operator", BUNDLE_SIGNER: "the bundle's signer"}
_INCIDENT_FIELDS = (
    ("id", "Incident"),
    ("classification", "Classification"),
    ("severity", "Severity"),
    ("status", "Status"),
    ("occurred_at", "Occurred"),
    ("aware_at", "Aware"),
)
_KNOWN = frozenset({
    "created_at", "incident", "bundles", "runs_without_evidence",
    "runs_with_unanchored_evidence", "cause", "text_sources", "does_not_prove", "links",
    "stated_cause", "approvals",
})  # fmt: skip
_KNOWN_APPROVAL = frozenset({*_APPROVAL_FACTS, "name", "sha256", "signer_trust"})
_KNOWN_CAUSE = frozenset({"text", "basis", "evidence", "source"})
_KNOWN_INCIDENT = frozenset({key for key, _ in _INCIDENT_FIELDS} | {"run_ids", "source"})
_KNOWN_BUNDLE = frozenset({
    "name", "run_ids", "members_signed", "signer_trust", "signer_fingerprints", "seal_notes",
})  # fmt: skip


def _items(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _said(value: object) -> str:
    return "not stated" if value in (None, "", []) else visible(value)


def _joined(value: object) -> str:
    return ", ".join(_said(v) for v in _items(value)) or "none"


def cause_lines(statement: dict[str, Any]) -> list[str]:
    """What the handover says of a cause, never as a fact.

    The basis is repeated as the signer wrote it. Where the handover does not bear it out,
    a line says so; it is never replaced by another one.
    """
    predicate = _mapping(statement.get("predicate"))
    cause = predicate.get("cause")
    if "stated_cause" in predicate:
        return _stated_cause_lines(statement, predicate["stated_cause"], cause)
    if cause == "not_stated":
        return [
            "this handover states no cause: a cause named in one of its fields is a claim of "
            "the operator or of a bundle's signer, and was not checked"
        ]
    if cause is None:
        return ["this handover does not say whether it states a cause"]
    return [f"this handover's signer claims a cause, which was not checked: {visible(cause)}"]


def _stated_cause_lines(statement: dict[str, Any], stated: object, cause: object) -> list[str]:
    entry = _mapping(stated)
    basis = entry.get("basis")
    text = _said(entry.get("text"))
    lines = [f"the operator claims a cause, basis {_said(basis)}, not checked: {text}"]
    evidence = [_mapping(item) for item in _items(entry.get("evidence"))]
    held = 0
    for item in evidence:
        kind, ref = item.get("kind"), item.get("ref")
        named = names_evidence(statement, kind, ref)
        held += named
        note = "whether it supports the cause was not checked"
        if kind == "link":
            note = "a claim too: its target was not opened"
        if not named:
            note = "NOT among the evidence this handover names"
        lines.append(f"evidence the operator names, {_said(kind)}: {_said(ref)} ({note})")
    if basis not in [b.value for b in CauseBasis]:
        lines.append("the basis is neither hypothesis nor supported: read it as not stated")
    elif basis == CauseBasis.SUPPORTED.value and (not held or held < len(evidence)):
        some = "not all of its evidence" if held else "no evidence for it"
        lines.append(f"called supported, but {some} is in this handover")
    if cause != OPERATOR or entry.get("source") != OPERATOR:
        lines.append("the handover's own fields disagree on whether, or by whom, a cause is stated")
    return lines


def render_report(
    statement: dict[str, Any],
    *,
    signer: Ed25519PublicKey,
    expected_key_id: bool,
    files: Sequence[FileResult] | None,
    approvals: Sequence[FileResult] | None = None,
) -> str:
    """The handover as plain text: what is stated and by whom, what was checked, the limits.

    *files* is ``None`` when no bundle was given, and *approvals* when no approval file was.
    *expected_key_id* says that the key's id was compared with one the reader got elsewhere.
    """
    # A bundle's signer is recorded by another hash of the same key (DER, not PEM), so one
    # key would read as two signers without this line.
    der = signer.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    fingerprint = f"sha256:{hashlib.sha256(der).hexdigest()}"
    predicate = _mapping(statement.get("predicate"))
    incident = _mapping(predicate.get("incident"))
    sources = _mapping(predicate.get("text_sources"))

    def who(source: object) -> str:
        return _WHO.get(str(source), "somebody the handover does not name")

    out = ["INCIDENT HANDOVER", ""]
    out += [f"Signed by the holder of key {signing_key_id(signer)}"]
    out += [f"Signed at {_said(predicate.get('created_at'))}, by the signer's own clock", ""]

    def bundle_signer(value: object) -> str:
        same = " (the key that signed this handover)" if value == fingerprint else ""
        return _said(value) + same

    out.append(f"STATED BY {who(incident.get('source')).upper()}, NOT CHECKED")
    out += [f"  {label}: {_said(incident.get(key))}" for key, label in _INCIDENT_FIELDS]
    out.append(f"  Linked runs: {_joined(incident.get('run_ids'))}")
    for link in map(_mapping, _items(predicate.get("links"))):
        out.append(
            f"  Link, {_said(link.get('kind'))}: {_said(link.get('ref'))} "
            f"(claim of {who(link.get('source'))}; the target was not opened)"
            f"{link_limit(link.get('kind'))}"
        )
    out += ["", "CAUSE", *(f"  {line}" for line in cause_lines(statement)), ""]

    out.append("STATED ABOUT EACH BUNDLE, NOT CHECKED AGAIN HERE")
    for entry in map(_mapping, _items(predicate.get("bundles"))):
        out += [
            f"  {_said(entry.get('name'))} (name given by {who(sources.get('bundles.name'))})",
            f"    Runs, by {who(sources.get('bundles.run_ids'))}: {_joined(entry.get('run_ids'))}",
            "    Bundle signed by: "
            + (", ".join(map(bundle_signer, _items(entry.get("signer_fingerprints")))) or "none"),
            f"    The handover's signer says this key was: {_said(entry.get('signer_trust'))}",
            f"    and that every file inside was signed: {_said(entry.get('members_signed'))}",
        ]
        out += [
            f"    Seal note, by {who(sources.get('bundles.seal_notes'))}: {_said(note)}"
            for note in _items(entry.get("seal_notes"))
        ]
    out.append(f"  Linked runs with no bundle: {_joined(predicate.get('runs_without_evidence'))}")
    told = [_mapping(e) for e in _items(predicate.get("approvals"))]
    if told:
        out += ["", "APPROVALS, AS THE HANDOVER'S SIGNER STATES THEM"]
    for entry in told:
        out += [
            f"  {_said(entry.get('name'))} (name given by {who(sources.get('approvals.name'))})",
            f"    Decision: {_said(entry.get('decision'))}, "
            f"signed {_said(entry.get('signed_at'))} by the approver's own clock",
            f"    Approver key: {_said(entry.get('approver_fingerprint'))}",
            f"    The handover's signer says this key was: {_said(entry.get('signer_trust'))}",
            f"    Proposal it approves: sha256 {_said(entry.get('proposal_sha256'))}",
        ]
    unknown = sorted(set(predicate) - _KNOWN)
    unknown += sorted(f"incident.{k}" for k in set(incident) - _KNOWN_INCIDENT)
    unknown += sorted(
        f"stated_cause.{k}" for k in set(_mapping(predicate.get("stated_cause"))) - _KNOWN_CAUSE
    )
    unknown += sorted({
        f"bundles.{k}"
        for entry in _items(predicate.get("bundles"))
        for k in set(_mapping(entry)) - _KNOWN_BUNDLE
    })
    unknown += sorted({f"approvals.{k}" for e in told for k in set(e) - _KNOWN_APPROVAL})
    if unknown:
        out.append(f"  Fields this version does not know, not shown: {_joined(unknown)}")

    out += ["", "CHECKED NOW", "  Signature of the handover: valid under the given key"]
    out.append(
        "  Key id: the same as the expected id"
        if expected_key_id
        else "  Key id: NOT CHECKED, no --expected-key-id was given"
    )
    if files is None:
        out.append("  Bundle files: NOT CHECKED, no --bundle was given")
    else:
        out += [
            f"  Bundle file {f.status.value.upper()}: {visible(f.name)}: {f.detail}" for f in files
        ]
        out.append(
            "  Bundle files: these are the files the signer named, all of them and no other"
            if all(f.ok for f in files)
            else "  Bundle files: FAILED, these are not exactly the files the signer named"
        )
        out.append("  What is inside a bundle: NOT CHECKED, run `nova verify` on each file")

    if approvals is None:
        if told:
            out.append("  Approval signatures: NOT CHECKED, no --approval was given")
    else:
        out += [
            f"  Approval file {f.status.value.upper()}: {visible(f.name)}: {f.detail}"
            for f in approvals
        ]
        out.append(
            "  Approval files: the ones the signer named, each signature checked here"
            if all(f.ok for f in approvals)
            else "  Approval files: FAILED, see above"
        )

    # Ours, whatever the statement says: its signer could have left them out.
    limits = [*DOES_NOT_PROVE, *([LINKS_DO_NOT_PROVE] if predicate.get("links") else [])]
    if "stated_cause" in predicate:
        limits[0] = CAUSE_DOES_NOT_PROVE
    if told:
        limits.append(APPROVALS_DO_NOT_PROVE)
    out += ["", "THIS DOES NOT PROVE", *(f"  - {limit}" for limit in limits)]
    out += [
        f"  - (added by the handover's signer) {_said(limit)}"
        for limit in _items(predicate.get("does_not_prove"))
        if limit not in limits
    ]
    return "\n".join(out) + "\n"
