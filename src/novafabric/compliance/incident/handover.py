"""Signed incident handover: which Evidence Bundles belong to which incident.

A bundle already proves its own files; an incident record is an unsigned local row.
This signs the two together as an in-toto Statement, so a recipient can tell that
neither was swapped on the way. The statement names each bundle by digest and copies
none of its records. It can also carry the operator's references to decisions,
approvals, investigations, pull requests and retests: the signature covers what was
typed, and nothing fetches or checks what a reference points at. Such a link is not an
approver's signature. A signed approval can be attached, and is verified first.

NovaFabric states no cause. The operator can state one, as a hypothesis or as supported by
evidence the statement names; it stays the operator's claim and nothing tests it. Other
values are words that somebody wrote too, and can name a cause: a classification, a run id,
a file name, a link, a note of a bundle's signer. ``text_sources`` says whose words each
such field holds. All of them are scanned for secrets, e-mail addresses and telephone numbers
first, because the recipient reads them. A telephone number is known only by how it is written
(see ``_PHONE``), and names of people are not recognised.

The key that checks a bundle ships inside it, so only the operator's evidence trust
list says who signed one. With a list, a bundle from any other key is refused;
without one, the statement says ``unanchored`` for each bundle and run.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from novafabric._command_line import nova_command
from novafabric.capture.secrets import scan_text_rule_ids
from novafabric.compliance.incident.approval_record import ApprovalRecordError, read_approval
from novafabric.compliance.incident.models import Incident
from novafabric.compliance.pii.detector import RegexDetector
from novafabric.evidence.bundle_verify import (
    ARCHIVE_OPEN_ERRORS,
    DEFAULT_MAX_MEMBERS,
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    BundleArchiveError,
    BundleVerification,
    TrustedKeysError,
    verify_bundle_archive,
)
from novafabric.evidence.intoto import INTOTO_STATEMENT_TYPE, dsse_sign

PREDICATE_HANDOVER = "https://novafabric.ai/incident-handover/v0"

#: Signed with the statement, so the limits travel with the claim.
DOES_NOT_PROVE = (
    "why the incident happened: no cause is stated or tested here, and one that a field "
    "in text_sources names is the claim of the party given there",
    "that the incident record is true or complete: the signer typed it",
    "that these bundles are all the evidence that exists",
    "who holds the signing key, unless its id was obtained separately",
    "when it was signed: created_at is the signer's own clock",
    "who signed a bundle marked unanchored: it verifies only under the key it ships",
    "that a run is fully sealed where its bundle carries seal_notes",
)

OPERATOR = "operator_asserted"
BUNDLE_SIGNER = "bundle_signer_asserted"
#: Every field that can hold words NovaFabric did not write, and whose they are. The
#: signer of a bundle is the one its ``signer_fingerprints`` and ``signer_trust`` describe.
#: ``links`` and ``stated_cause`` are added when present. A new field with such words
#: belongs here, and in the secret scan of :func:`build_handover`.
TEXT_SOURCES = {
    "subject.name": OPERATOR,
    "incident": OPERATOR,
    "bundles.name": OPERATOR,
    "bundles.run_ids": BUNDLE_SIGNER,
    "bundles.seal_notes": BUNDLE_SIGNER,
    "runs_without_evidence": OPERATOR,
    "runs_with_unanchored_evidence": OPERATOR,
}

LINK_KINDS = ("decision", "approval", "investigation", "pull_request", "retest")
MAX_LINKS = 100
#: One printable word: an id or a URL, never a sentence that could hold content.
_LINK_REF = re.compile(r"[!-~]{1,2048}")
#: Added to ``does_not_prove`` when links are present.
LINKS_DO_NOT_PROVE = (
    "that a link's target exists, says what the link implies, or concerns this "
    "incident: links are the signer's claims and nothing fetched or checked them"
)
#: Added to ``does_not_prove`` when a signed approval is attached.
APPROVALS_DO_NOT_PROVE = (
    "what an approval approved, that it concerns this incident, or that the approver saw "
    "any of this evidence: it names a proposal by digest, and its time is the approver's clock"
)

MAX_CAUSE_CHARS = 1000
CAUSE_EVIDENCE_KINDS = ("bundle", "run", "link")
#: Takes the place of the first ``DOES_NOT_PROVE`` line when the operator states a cause.
CAUSE_DOES_NOT_PROVE = (
    "why the incident happened: the stated cause is the operator's claim, and so is "
    "the word `supported`. Nothing tested the cause, or that the evidence named for it bears it out"
)


class CauseBasis(str, Enum):
    HYPOTHESIS = "hypothesis"
    SUPPORTED = "supported"


@dataclass(frozen=True)
class StatedCause:
    """A cause in the operator's words; *evidence* is ``KIND=REF``, see ``CAUSE_EVIDENCE_KINDS``."""

    text: str
    basis: CauseBasis = CauseBasis.HYPOTHESIS
    evidence: Sequence[str] = ()


class HandoverError(ValueError):
    """A value cannot be signed in a handover."""


_DETECTOR = RegexDetector()


def _holds_email(value: str) -> bool:
    # Only this kind: its phone and name patterns match run ids, dates and titles.
    return any(span.entity_type == "EMAIL" for span in _DETECTOR.detect(value))


#: A date, year first or day first: after "01" or "001" it is an index and a date.
_DATE = (
    r"(?:(?:19|20)\d\d(?:-(?:0[1-9]|1[0-2])-|(?:0[1-9]|1[0-2]))(?:0[1-9]|[12]\d|3[01])"
    r"|(?:0[1-9]|[12]\d|3[01])-(?:0[1-9]|1[0-2])-(?:19|20)\d\d)(?!\d)"
)
#: Only numbers written the way people write them. A bare run of digits is as likely an
#: epoch time or an id, and digits with spaces are how counts and shapes are written, so
#: both pass where nothing else marks a number (see ``_MARKED_PHONE``); so does anything
#: inside a longer word.
_PHONE = re.compile(
    # With "+" and a country code, grouped or not.
    r"(?<![A-Za-z0-9])\+[1-9](?:[ .()-]{0,2}\d){6,14}(?![A-Za-z0-9])"
    # The other forms start a token or follow "Tel.", never a decimal point or the
    # minutes or seconds of a time.
    r"|(?<![A-Za-z0-9+-])(?<!\d\.)(?<!\d:)(?:"
    # 3-3-4 digits: spaces only after "1" or "(...)", else "-" or "." twice.
    r"1[ .-]\d{3}[ .-]\d{3}[ .-]\d{4}"
    r"|\(\d{3}\) ?\d{3}[ .-]\d{4}"
    r"|\d{3}([.-])\d{3}\1\d{4}"
    # An Italian mobile: 32x to 39x, then seven digits.
    r"|3[2-9]\d[ -]\d{7}"
    # Neither form below begins with a number that only counts something dated.
    r"|(?!0\d{0,4}[ -]" + _DATE + r")(?:"
    # 00 and a country code, then groups.
    r"00[1-9]\d{0,2}(?=[ -])(?:\)?[ -]?\(?\d){8,14}"
    # A leading 0, then groups of 9 to 11 digits in all. Not a day-month-year date.
    r"|(?!0\d[ -]\d\d[ -](?:19|20)\d\d)(?=\(?0[1-9]\d{0,3}\)?[ -]\d\d)\(?0(?:\)?[ -]?\d){8,10}"
    r"))(?![A-Za-z0-9])(?![.:-]\d)"
)
#: A bare run of digits after a word that says it is a telephone number, with up to four
#: characters between them, or written as the value of that name in JSON and the like
#: (``"phone" : ["..."]``, also with its quotes escaped). "tel" inside "hotel" and "phone"
#: inside "headphone" are not that word, and a date written ``20261230`` is not the number.
_MARKED_PHONE = re.compile(
    r"(?<![A-Za-z])(?:telephone|phone|tel\.?|mobile|whatsapp|fax)"
    r"(?:[ _]?(?:number|no\.?|nr\.?))?"
    # Up to four marks, or none, each after as many spaces or tabs as aligned columns use.
    r"""(?:(?:[ \t]{0,64}+[:=#("']){1,4}[ \t]{0,64}+|[ \t]{1,64}+"""
    # A quote that closes the name, ":" or "=", a list's bracket, a quote that opens.
    r"""|(?:\\?["'])?[ \t]{0,64}+[:=][ \t]{0,64}+\[?[ \t]{0,64}+(?:\\?["'])?)"""
    r"(?!(?:19|20)\d\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?![A-Za-z0-9]))"
    r"\d{7,15}(?![A-Za-z0-9])(?![.:-]\d)",
    re.IGNORECASE,
)
#: Non-breaking, thin and other typographic spaces.
_SPACES = re.compile(r"[\u00a0\u2000-\u200a\u202f\u205f\u3000]")
#: A word processor's hyphen, between two digits. Elsewhere such a dash is punctuation.
_DASHES = re.compile(r"(?<=\d)[\u2010-\u2015\u2212](?=\d)")


def _holds_phone(value: str) -> bool:
    text = _DASHES.sub("-", _SPACES.sub(" ", value))
    return _PHONE.search(text) is not None or _MARKED_PHONE.search(text) is not None


def _refuse_secrets(values: Iterable[tuple[str, str]]) -> None:
    """Refuse the first ``(field, value)`` with a secret or personal contact details.

    Only the field is named, never the value.
    """
    for name, value in values:
        if rules := scan_text_rule_ids(value):
            raise HandoverError(
                f"{name} looks like it holds a secret ({', '.join(rules)}); nothing was signed"
            )
        if _holds_email(value):
            raise HandoverError(f"{name} holds an e-mail address; nothing was signed")
        if _holds_phone(value):
            raise HandoverError(f"{name} holds a telephone number; nothing was signed")


def _numbered(values: Iterable[str], name: str) -> list[tuple[str, str]]:
    return [(name.format(n), value) for n, value in enumerate(values, 1)]


def names_evidence(statement: dict[str, Any], kind: object, ref: object) -> bool:
    """Whether *statement* itself names this evidence, exactly once for a bundle's name.

    A linked run that no bundle covers is named, but as a run without evidence. The
    recipient uses this on a statement of any shape.
    """

    def entries(holder: object, key: str) -> list[dict[str, Any]]:
        value = holder.get(key) if isinstance(holder, dict) else None
        return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []

    if not isinstance(ref, str):
        return False
    predicate = statement.get("predicate")
    if kind == "bundle":
        return [s.get("name") for s in entries(statement, "subject")].count(ref) == 1
    if kind == "run":
        held = [b.get("run_ids") for b in entries(predicate, "bundles")]
        return any(isinstance(ids, list) and ref in ids for ids in held)
    return kind == "link" and any(link.get("ref") == ref for link in entries(predicate, "links"))


def _cause_entry(cause: StatedCause) -> dict[str, Any]:
    """*cause* as a signed claim; its evidence is compared once the statement is built."""
    text = cause.text
    if not text.strip() or len(text) > MAX_CAUSE_CHARS or not text.isprintable():
        raise HandoverError(
            f"the cause must be one printable line of 1 to {MAX_CAUSE_CHARS} characters"
        )
    _refuse_secrets([("the cause", text)])
    if len(cause.evidence) > MAX_LINKS:
        raise HandoverError(f"at most {MAX_LINKS} references to evidence for the cause")
    evidence = []
    for number, item in enumerate(cause.evidence, 1):
        kind, _, ref = item.partition("=")
        if kind not in CAUSE_EVIDENCE_KINDS or not ref:
            raise HandoverError(
                f"cause evidence {number} is not KIND=REF with KIND one of "
                f"{', '.join(CAUSE_EVIDENCE_KINDS)}"
            )
        evidence.append({"kind": kind, "ref": ref})
    basis = CauseBasis(cause.basis)
    if basis is CauseBasis.SUPPORTED and not evidence:
        raise HandoverError(
            "a supported cause must name evidence this handover holds; without any, "
            "it is a hypothesis"
        )
    return {"text": text, "basis": basis.value, "evidence": evidence, "source": OPERATOR}


def _require_named_evidence(statement: dict[str, Any], evidence: list[dict[str, str]]) -> None:
    where = {
        "bundle": "the file name of exactly one bundle",
        "run": "a run that one of the bundles holds",
        "link": "the REF of one of the links",
    }
    for number, item in enumerate(evidence, 1):
        if not names_evidence(statement, item["kind"], item["ref"]):
            raise HandoverError(
                f"cause evidence {number} ({item['kind']}) is not {where[item['kind']]}"
            )


def _link_entry(number: int, link: str) -> dict[str, str]:
    """``KIND=REF`` as a signed claim. Errors never echo the value: it may be a secret."""
    kind, _, ref = link.partition("=")
    if kind not in LINK_KINDS:
        raise HandoverError(
            f"link {number} is not KIND=REF with KIND one of {', '.join(LINK_KINDS)}"
        )
    if not _LINK_REF.fullmatch(ref):
        raise HandoverError(
            f"link {number} ({kind}): REF must be 1 to 2048 printable ASCII characters "
            "with no spaces"
        )
    # A query string or a user:password@ part is where URLs carry credentials.
    try:
        parts = urlsplit(ref)
    except ValueError as exc:
        raise HandoverError(f"link {number} ({kind}): REF is not a usable URL") from exc
    if parts.query or "@" in parts.netloc:
        raise HandoverError(
            f"link {number} ({kind}): remove the query string or user name from the URL"
        )
    if scan_text_rule_ids(ref):
        raise HandoverError(f"link {number} ({kind}): REF looks like it holds a secret")
    if _holds_email(ref):
        raise HandoverError(f"link {number} ({kind}): REF holds an e-mail address")
    if _holds_phone(ref):
        raise HandoverError(f"link {number} ({kind}): REF holds a telephone number")
    return {"kind": kind, "ref": ref, "source": OPERATOR}


def _bundle_entry(path: Path, anchors: Sequence[bytes]) -> tuple[str, BundleVerification]:
    """``(sha256, verification)`` of a bundle that verifies, else refuse."""
    try:
        # One handle for the digest and the check, so both see the same file.
        with path.open("rb") as handle:
            digest = hashlib.sha256()
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
            with zipfile.ZipFile(handle) as zf:
                outcome = verify_bundle_archive(
                    zf,
                    trusted_public_pems=anchors,
                    max_uncompressed_bytes=DEFAULT_MAX_UNCOMPRESSED_BYTES,
                    max_members=DEFAULT_MAX_MEMBERS,
                )
    except ARCHIVE_OPEN_ERRORS as exc:
        raise HandoverError(f"{path.name} is not a readable ZIP: {exc}") from exc
    except BundleArchiveError as exc:
        raise HandoverError(f"{path.name} is not a readable Evidence Bundle: {exc}") from exc
    if outcome.signatures.signer_not_trusted:
        raise HandoverError(
            f"{path.name} is signed by a key that is not in the evidence trust list"
        )
    if not outcome.ok:
        raise HandoverError(
            f"{path.name} does not verify; run `{nova_command('nova verify', path)}` to see why"
        )
    return digest.hexdigest(), outcome


def _approval_entry(path: Path) -> dict[str, str]:
    """A signed approval as digest, decision and key: never the approver's name."""
    try:
        record = read_approval(path)
    except ApprovalRecordError as exc:
        raise HandoverError(f"{path.name} is not accepted as an approval: {exc}") from exc
    return {"name": path.name, **asdict(record)}


def build_handover(
    incident: Incident,
    bundles: Sequence[Path],
    signer: Any,
    *,
    now: datetime,
    links: Sequence[str] = (),
    cause: StatedCause | None = None,
    approvals: Sequence[Path] = (),
) -> dict[str, Any]:
    """A signed DSSE envelope linking *incident* to *bundles* and ``KIND=REF`` *links*.

    *approvals* are files of signed promotion approvals, each verified before it is named.

    Raises:
        HandoverError: a bundle does not verify, is signed by a key outside the
            operator's trust list, or holds no run the incident names; the
            configured trust list cannot be used; a link, an approval or the cause is
            refused; or a text to be signed holds an e-mail address or a telephone number, or
            looks like a secret.
    """
    # Before anything else can fail: the errors below name the incident and the files.
    _refuse_secrets(
        [
            ("the incident id", incident.id),
            ("the classification", incident.classification),
            *_numbered(incident.run_ids, "run id {} of the incident"),
            *_numbered((path.name for path in bundles), "the file name of bundle {}"),
            *_numbered((path.name for path in approvals), "the file name of approval {}"),
        ]
    )
    # Here, as the MCP tool does: importing the CLI does not load the serve package.
    from novafabric.serve.evidence_verify import evidence_trust_anchors  # noqa: PLC0415

    try:
        anchors = evidence_trust_anchors()
    except TrustedKeysError as exc:
        raise HandoverError(str(exc)) from exc
    if len(links) > MAX_LINKS:
        raise HandoverError(f"at most {MAX_LINKS} links")
    claims = [_link_entry(number, link) for number, link in enumerate(links, 1)]
    stated = None if cause is None else _cause_entry(cause)
    if len(approvals) > MAX_LINKS:
        raise HandoverError(f"at most {MAX_LINKS} approvals")
    # One file given twice is one approval, not two.
    by_digest: dict[str, dict[str, str]] = {}
    for path in approvals:
        entry = _approval_entry(path)
        by_digest.setdefault(entry["sha256"], entry)
    approved = list(by_digest.values())
    linked = set(incident.run_ids)
    subjects: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    covered: set[str] = set()
    anchored: set[str] = set()
    for number, path in enumerate(bundles, 1):
        sha256, outcome = _bundle_entry(path, anchors)
        run_ids = sorted(outcome.signatures.signed_run_ids)
        notes = list(outcome.signatures.seal_notes)
        _refuse_secrets(
            [
                *_numbered(run_ids, f"run id {{}} in bundle {number}"),
                *_numbered(notes, f"seal note {{}} of bundle {number}"),
            ]
        )
        if not linked.intersection(run_ids):
            raise HandoverError(f"{path.name} holds no run linked to {incident.id}")
        covered.update(run_ids)
        if outcome.signer_trust == "anchored":
            anchored.update(run_ids)
        subjects.append({"name": path.name, "digest": {"sha256": sha256}})
        entries.append(
            {
                "name": path.name,
                "run_ids": run_ids,
                "members_signed": outcome.members_signed,
                "signer_trust": outcome.signer_trust,
                "signer_fingerprints": list(outcome.signatures.signer_fingerprints),
                "seal_notes": notes,
            }
        )

    # An allowlist: the title, history and extensions are free text that never
    # passed a redaction boundary.
    record = incident.model_dump(
        mode="json",
        include={
            "id",
            "classification",
            "severity",
            "status",
            "run_ids",
            "occurred_at",
            "aware_at",
        },
    )
    does_not_prove = list(DOES_NOT_PROVE)
    text_sources = dict(TEXT_SOURCES)
    optional: dict[str, Any] = {}
    # Absent when not given, so a handover without them is unchanged.
    if stated is not None:
        optional["stated_cause"] = stated
        text_sources["stated_cause"] = OPERATOR
        does_not_prove[0] = CAUSE_DOES_NOT_PROVE
    if claims:
        optional["links"] = claims
        text_sources["links"] = OPERATOR
        does_not_prove.append(LINKS_DO_NOT_PROVE)
    if approved:
        optional["approvals"] = approved
        text_sources["approvals.name"] = OPERATOR
        does_not_prove.append(APPROVALS_DO_NOT_PROVE)
    statement = {
        "_type": INTOTO_STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_HANDOVER,
        "predicate": {
            "created_at": now.isoformat(),
            "incident": {**record, "source": OPERATOR},
            "bundles": entries,
            "runs_without_evidence": sorted(linked - covered),
            # Covered, but only by bundles whose signer nothing checked.
            "runs_with_unanchored_evidence": sorted((linked & covered) - anchored),
            "cause": "not_stated" if stated is None else OPERATOR,
            "text_sources": text_sources,
            "does_not_prove": does_not_prove,
            **optional,
        },
    }
    if stated is not None:
        _require_named_evidence(statement, stated["evidence"])
    return dsse_sign(statement, signer)
