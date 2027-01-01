"""Signature, manifest-hash and subject checks for an Evidence Bundle.

Every bundle carries a verification recipe (``VERIFIER_INSTRUCTIONS`` in
:mod:`novafabric.evidence.bundle`) with five steps. ``nova verify <bundle>.zip``
used to perform only step 2 — recompute each artifact digest — so a bundle whose
signed attestation had been edited, with the edited file's digest written back into
``manifest.json``, verified as PASSED. This module performs steps 1, 3 and 4:

1. ``manifest_hash`` equals the canonical hash of the manifest without that field.
3. Every attestation in ``attestations[]`` has a ``signatures[]`` entry, its DSSE
   signature verifies under the key in that entry's ``certificate_path``, and the
   detached ``signature_path`` file is the envelope's own signature.
4. Each statement's subject digests equal the attestation's ``subject_hashes`` in the
   manifest, and a run-capsule statement's subject is one of the manifest's
   ``subject.capsule_hash`` values. The run subject is also recomputed from the
   bundle's own ``run-capsule/`` copy (v2 or v1 capsule root), and a lineage subject
   from its ``edges.jsonl``: ``manifest.json`` is not signed and its ``manifest_hash``
   is a self-hash anyone can recompute, so a subject compared only with the manifest
   binds nothing. Every file under ``run-capsule/`` must lie in a copy whose root a
   verified run statement signs.

The key that checks the signatures ships *inside* the bundle, so on its own a pass
proves the bundle is internally consistent and was signed as a whole — not who
signed it. Passing ``trusted_public_pem`` (``nova verify --public-key``) pins the
signer; without it the report names the key so the caller can compare it out of band.

Step 6 (ADR-0011 Amendment 7): ``attestations/bundle.intoto.json`` signs the digest of
every member and the manifest's fields, so ``README.md``, the vendored ``schemas/`` and
``verifier_instructions`` cannot be rewritten. A bundle without it (exported before the
statement existed) still verifies its signed content but reports ``members_signed:
False`` and its ``unsigned_members``; one whose run statement names the statement but
lacks it fails.

A capsule copy of a capture that stopped part way (``metadata.capture_incomplete``)
fails too, as ``nova verify`` fails the capsule directory: its files can be exactly
the signed ones and still not be the whole run.

:func:`verify_bundle_archive` runs the whole recipe (step 2's digests too) over an open
ZIP. It is the one verifier behind both ``nova verify <bundle>.zip`` and ``nova serve``'s
``POST /api/evidence/{bundle_id}/verify``, whose anchor is the operator trust list read by
:func:`load_trusted_public_keys` — so the CLI and the dashboard cannot disagree.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import importlib
import json
import lzma
import os
import re
import stat
import sys
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Final, Literal

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from novafabric._capsule_incomplete import (
    incomplete_capsule_message,
    manifest_bytes_mark_incomplete,
)
from novafabric._decode_error import without_document
from novafabric.evidence.bundle import (
    CURATION_FILENAME,
    MEMBERS_CERTIFICATE,
    MEMBERS_ENVELOPE,
    MEMBERS_SIGNATURE,
    MEMBERS_STATEMENT_FILES,
    PREDICATE_BUNDLE_MEMBERS,
    PREDICATE_ENERGY,
    PREDICATE_LINEAGE,
    PREDICATE_REDACTION,
    PREDICATE_RUN,
    _canonical_manifest_hash,
    _media_type_for,
    manifest_core,
    members_digest,
    seal_notes_of,
)
from novafabric.evidence.intoto import dsse_verify
from novafabric.evidence.merkle import roots_over_streams
from novafabric.evidence.selection import (
    CURATED_NOTE,
    SELECTION_FILENAME,
    BundleSelection,
    RepeatedKeyError,
    SelectionError,
    _unique_keys,
    parse_selection,
)
from novafabric.evidence.signing import verify_with_pem
from novafabric.evidence.zip_layout import layout_problems, name_warnings


def _line(template: str, *values: object) -> str:
    """An error line that repeats *values* of the bundle: its author chose them.

    The line reads as before; its ``plain`` wording repeats a value only when it is a
    number, a name in the form of a name, or a line that has a plain wording itself
    (:func:`_said`). ``BundleVerification.problems(quote_free_text=False)`` returns that.
    """
    from novafabric.trust.novaseal._quoted import Reason, shown_name  # noqa: PLC0415

    def plain(value: object) -> object:
        if isinstance(value, Reason):
            return value.plain
        return value if isinstance(value, int) else shown_name(value)

    return Reason(template.format(*values), template.format(*map(plain, values)))


def _run_id(value: object) -> object:
    """A run id (or capsule hash) of the bundle, for :func:`_line`: plain only as an id.

    Stricter than a file name. What is not text is left for :func:`_line` to decide.
    """
    from novafabric.trust.novaseal._quoted import (  # noqa: PLC0415
        SHA256_HEX,
        Reason,
        shown_id,
    )

    if not isinstance(value, str):
        return value
    return Reason(value, value if SHA256_HEX.fullmatch(value) else shown_id(value))


def _said(line: str) -> str:
    """*line*, one NovaFabric worded, marked so that :func:`_line` repeats it."""
    from novafabric.trust.novaseal._quoted import Reason, plain_line  # noqa: PLC0415

    return Reason(line, plain_line(line))


@dataclass
class BundleSignatureReport:
    """Outcome of the signature, manifest-hash and subject checks."""

    manifest_hash_ok: bool = False
    attestations_checked: int = 0
    unsigned: list[str] = field(default_factory=list)
    bad_signatures: list[str] = field(default_factory=list)
    bad_subjects: list[str] = field(default_factory=list)
    signer_fingerprints: list[str] = field(default_factory=list)
    signer_not_trusted: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    #: ``predicate.run_id`` of every run statement whose signature and subject verified.
    signed_run_ids: list[str] = field(default_factory=list)
    #: Members a verified legacy signature covers: capsule-copy files, lineage edges,
    #: and each verified envelope with its detached signature and key (ADR-0011 Am. 7).
    signed_members: set[str] = field(default_factory=set)
    #: The verified members statement's predicate, when the bundle carries one.
    members_predicate: dict[str, Any] | None = None
    #: Whether a verified run statement names a members statement (``members_statement``).
    members_statement_promised: bool = False
    #: Carried post-seal files: ``bundle_path`` -> ``sha256:`` digest, as the trusted
    #: run statements sign them.
    carried: dict[str, str] = field(default_factory=dict)
    #: What verified run statements record their capsule's seal not to cover. A note
    #: does not fail the bundle; a reader must not take the run as fully sealed.
    seal_notes: list[str] = field(default_factory=list)
    #: The predicates those notes were written from, for a reader that may not be
    #: told every file name in them.
    run_predicates: list[dict[str, Any]] = field(default_factory=list)
    #: The capsule copies a verified run statement signs: ``run-capsule/``, or
    #: ``run-capsule/<run_id>/`` for each member of a capsule set.
    capsule_copies: list[str] = field(default_factory=list)
    #: Envelope path -> fingerprint of the key its signature verified under.
    signers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return (
            self.manifest_hash_ok
            and self.attestations_checked > 0
            and not self.unsigned
            and not self.bad_signatures
            and not self.bad_subjects
            and not self.signer_not_trusted
            and not self.errors
        )


def _bare(digest: object) -> str:
    return str(digest or "").removeprefix("sha256:")


def _public_key_fingerprint(public_pem: bytes) -> str:
    key = serialization.load_pem_public_key(public_pem)
    raw = key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _capsule_hashes(manifest: dict[str, Any]) -> set[str]:
    subject = manifest.get("subject")
    subjects = subject if isinstance(subject, list) else [subject]
    return {
        _bare(s["capsule_hash"])
        for s in subjects
        if isinstance(s, dict) and isinstance(s.get("capsule_hash"), str) and s["capsule_hash"]
    }


def _subject_run_ids(manifest: dict[str, Any]) -> dict[str, object]:
    """Manifest ``subject`` entries' ``run_id`` labels, keyed by bare ``capsule_hash``."""
    subject = manifest.get("subject")
    subjects = subject if isinstance(subject, list) else [subject]
    return {
        _bare(s["capsule_hash"]): s["run_id"]
        for s in subjects
        if isinstance(s, dict) and isinstance(s.get("capsule_hash"), str) and "run_id" in s
    }


def _run_id_problem(statement: object, subject_run_ids: dict[str, object]) -> str:
    """A manifest subject labelled with a run id other than the one its run statement signs.

    ``manifest.json`` is not signed, so its ``subject.run_id`` is only a label; the run
    statement's ``predicate.run_id`` is what the signer vouched for. A relabelled subject
    would show a recipient (and ``nova serve``) the wrong run.
    """
    if not isinstance(statement, dict) or statement.get("predicateType") != PREDICATE_RUN:
        return ""
    signed = _predicate_run_id(statement)
    if signed is None:
        return ""
    for digest in _statement_digests(statement):
        label = subject_run_ids.get(digest)
        if label is not None and label != signed:
            return "manifest subject.run_id ≠ the run_id the run statement signs"
    return ""


def _as_list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


#: The builders write up to four attestations per run and one more per bundle, so this
#: is some 5,000 runs: more than :data:`DEFAULT_MAX_MEMBERS` lets one bundle hold.
MAX_ATTESTATIONS: Final = 20_000
#: A certificate (a public key in PEM) or a detached signature: about 100 and 64 bytes
#: as the builders write them.
MAX_KEY_MEMBER_BYTES: Final = 64 * 1024
#: Upper bound on one JSON document that is parsed whole: an attestation envelope, a
#: redaction proof or the capsule copy's signed manifest. The largest the builders write
#: is the members statement, about 30 MB for :data:`DEFAULT_MAX_MEMBERS` members with
#: 150-byte paths.
MAX_DOCUMENT_BYTES: Final = 64 * 1024 * 1024
#: What one parsed document may hold, counted before parsing (a list or object two, a
#: comma or colon one; :func:`novafabric.diff._shape.scan_json_line`), since a parsed
#: value costs far more than its two or three bytes. A members statement for
#: :data:`DEFAULT_MAX_MEMBERS` members is some 200,000.
MAX_DOCUMENT_VALUES: Final = 2_000_000
#: The same over every attestation envelope and statement of one bundle, part of which
#: the report keeps: room for some 5,000 runs and a full members statement.
MAX_TOTAL_ENVELOPE_BYTES: Final = 256 * 1024 * 1024
MAX_TOTAL_ENVELOPE_VALUES: Final = 4_000_000
#: And over every redaction proof and signed manifest of its capsule copies.
MAX_TOTAL_RECORD_BYTES: Final = 256 * 1024 * 1024
MAX_TOTAL_RECORD_VALUES: Final = 8_000_000
#: Certificates and detached signatures kept for reuse; past this they are read again.
MAX_KEPT_KEY_BYTES: Final = 4 * 1024 * 1024


def check_json_size(
    data: bytes, max_values: int | None = None, max_depth: int | None = None
) -> int:
    """The values *data* would parse into; refuses it before anything is built.

    Raises:
        ValueError: more than *max_values* (default :data:`MAX_DOCUMENT_VALUES`), nested
            deeper than *max_depth* (default :data:`MAX_MANIFEST_DEPTH`), or not UTF-8.
    """
    from novafabric.diff._shape import (  # noqa: PLC0415
        TooDeepError,
        TooManyValuesError,
        UnbalancedError,
        scan_json_line,
    )

    most = MAX_DOCUMENT_VALUES if max_values is None else max_values
    # ``json.loads`` also reads UTF-16 and UTF-32, which the count would misread.
    if b"\0" in data:
        raise ValueError("the JSON is not UTF-8")
    try:
        return scan_json_line(
            data,
            most,
            MAX_MANIFEST_DEPTH if max_depth is None else max_depth,
            refuse_unbalanced=True,
        )
    except TooManyValuesError:
        raise ValueError(f"holds more than {most} JSON values and separators") from None
    except TooDeepError:
        raise ValueError("the JSON is nested too deeply") from None
    except UnbalancedError:
        raise ValueError("the JSON has unbalanced brackets") from None


class _ParseBudget:
    """What one bundle's documents of one kind may hold together."""

    def __init__(self, what: str, max_bytes: int, max_values: int) -> None:
        self._what, self._max_bytes, self._max_values = what, max_bytes, max_values
        self._bytes = self._values = 0

    def over(self) -> str:
        """Why nothing more is parsed; "" while there is room."""
        if self._bytes > self._max_bytes:
            return f"the {self._what} hold more than {self._max_bytes} bytes"
        if self._values > self._max_values:
            return f"the {self._what} hold more than {self._max_values} JSON values"
        return ""

    def take(self, data: bytes) -> None:
        """Count *data*'s bytes; raise ``ValueError`` when over."""
        self._bytes += len(data)
        if why := self.over():
            raise ValueError(why)

    def scan(self, data: bytes) -> None:
        """Count *data*'s values; a refused document costs a whole one."""
        if why := self.over():
            raise ValueError(why)
        try:
            self._values += check_json_size(data)
        except ValueError:
            self._values += MAX_DOCUMENT_VALUES
            raise
        if why := self.over():
            raise ValueError(why)


def _envelope_budget() -> _ParseBudget:
    return _ParseBudget("envelopes", MAX_TOTAL_ENVELOPE_BYTES, MAX_TOTAL_ENVELOPE_VALUES)


def _record_budget() -> _ParseBudget:
    return _ParseBudget("capsule records", MAX_TOTAL_RECORD_BYTES, MAX_TOTAL_RECORD_VALUES)


#: The one certificate form, which the builders write: a single PEM block and nothing
#: else (the final newline may be missing). The loader also takes text around the block
#: and a second block; the browser verifier could not agree on that.
_CERTIFICATE_PEM: Final = re.compile(
    rb"-----BEGIN PUBLIC KEY-----\r?\n(?:[A-Za-z0-9+/=]+\r?\n)+"
    rb"-----END PUBLIC KEY-----(?:\r?\n)?"
)


def verify_bundle_signatures(
    manifest: dict[str, Any],
    read: Callable[[str], bytes],
    names: set[str],
    trusted_public_pem: bytes | None = None,
    *,
    trusted_public_pems: Sequence[bytes] = (),
    chunks: Callable[[str], Iterable[bytes]] | None = None,
    size: Callable[[str], int] | None = None,
    records: _ParseBudget | None = None,
) -> BundleSignatureReport:
    """Run recipe steps 1, 3 and 4 over a bundle's manifest and members.

    Every malformed or hostile input is reported in a field of the returned report;
    nothing in the manifest, an envelope, a certificate or a signed statement makes
    this function raise. The signing key ships inside the bundle, so an attacker can
    sign any statement — its shape is untrusted even when its signature verifies.

    Args:
        manifest: the parsed ``manifest.json``.
        read: returns the bytes of a bundle member by its path.
        chunks: returns a member in pieces, for the contents that are only hashed;
            unset, they are read with *read*, one member at a time.
        size: a member's declared size, to refuse one over its limit unread.
        names: every member path present in the bundle.
        trusted_public_pem: optional PEM public key the signer must match.
        trusted_public_pems: further PEM public keys (an operator trust list); with
            any key given, every attestation's signer must be one of them.
    """
    report = BundleSignatureReport()

    stored = manifest.get("manifest_hash")
    if not stored:
        report.errors.append("manifest.json has no manifest_hash")
    else:
        report.manifest_hash_ok = stored == _canonical_manifest_hash(manifest)

    raw_attestations = manifest.get("attestations")
    if not isinstance(raw_attestations, list):
        report.errors.append("manifest attestations is not a list")
        raw_attestations = []
    if not raw_attestations:
        report.errors.append("the bundle lists no attestations — nothing binds it to a signer")
    if len(raw_attestations) > MAX_ATTESTATIONS:
        report.errors.append(
            f"the bundle lists {len(raw_attestations)} attestations (limit {MAX_ATTESTATIONS})"
        )
        raw_attestations = []
    by_envelope = {
        s.get("envelope_path"): s
        for s in _as_list(manifest.get("signatures"))
        if isinstance(s, dict) and isinstance(s.get("envelope_path"), str)
    }
    anchors = ([trusted_public_pem] if trusted_public_pem else []) + list(trusted_public_pems)
    trusted_fps = {_public_key_fingerprint(pem) for pem in anchors} or None
    capsule_hashes = _capsule_hashes(manifest)
    subject_run_ids = _subject_run_ids(manifest)
    covered_copies = report.capsule_copies
    signed_runs: list[_SignedRun] = []
    listed_paths: set[str] = set()
    hashed: dict[str, Any] = {}

    def bounded(name: str, limit: int | None = None) -> bytes:
        """A member that is held whole, so within *limit* bytes."""
        most = MAX_DOCUMENT_BYTES if limit is None else limit
        if size is None or size(name) <= most:
            data = read(name)
            if len(data) <= most:
                return data
        raise ValueError(f"{name} is larger than {most} bytes")

    envelopes = _envelope_budget()
    records = records or _record_budget()
    kept_key_bytes = 0

    def proof(name: str) -> bytes:
        """A redaction proof, counted with the other capsule records."""
        if why := records.over():
            raise ValueError(why)
        data = bounded(name)
        records.take(data)
        records.scan(data)
        return data

    def key_member(name: str) -> bytes:
        """A certificate or detached signature, which many attestations may name."""
        nonlocal kept_key_bytes
        key = f"key:{name}"
        if key not in hashed and kept_key_bytes > MAX_KEPT_KEY_BYTES:
            return bounded(name, MAX_KEY_MEMBER_BYTES)
        new = key not in hashed
        content: bytes = _once(hashed, key, lambda: bounded(name, MAX_KEY_MEMBER_BYTES))
        if new:
            kept_key_bytes += len(content)
        return content

    for att in raw_attestations:
        if envelopes.over():
            break
        if not isinstance(att, dict):
            report.errors.append(_line("attestation entry is not an object: {!r:.60}", att))
            continue
        path = att.get("path")
        if not isinstance(path, str):
            report.errors.append(_line("attestation path is not a string: {!r:.60}", path))
            continue
        if path in listed_paths:
            # Refused before its subject is recomputed: that reads the whole capsule copy.
            report.errors.append(
                _line("attestation path is listed more than once: {!r:.200}", path)
            )
            continue
        listed_paths.add(path)
        sig = by_envelope.get(path)
        if sig is None:
            report.unsigned.append(_line("{}", path))
            continue
        cert_path = sig.get("certificate_path")
        detached = sig.get("signature_path")
        if path not in names or not isinstance(cert_path, str) or cert_path not in names:
            report.bad_signatures.append(_line("{} (envelope or certificate missing)", path))
            continue
        try:
            raw_envelope = bounded(path)
            envelopes.take(raw_envelope)
            envelopes.scan(raw_envelope)
            envelope = json.loads(raw_envelope, object_pairs_hook=_unique_keys)
            del raw_envelope
            cert = key_member(cert_path)
            if not _CERTIFICATE_PEM.fullmatch(cert):
                raise ValueError("not one PEM public key")
            statement = dsse_verify(
                envelope,
                lambda pae, s, c=cert: verify_with_pem(c, pae, s),
                check_payload=envelopes.scan,
            )
            if detached and (
                not isinstance(detached, str)
                or detached not in names
                or key_member(detached) != base64.b64decode(envelope["signatures"][0]["sig"])
            ):
                raise ValueError("detached signature differs from the envelope signature")
            fingerprint = _public_key_fingerprint(cert)
        except (
            ValueError, KeyError, IndexError, TypeError, AttributeError,
            binascii.Error, UnsupportedAlgorithm, RecursionError,
        ) as exc:
            from novafabric.trust.novaseal._quoted import Reason, shown_name  # noqa: PLC0415

            kind = type(exc).__name__
            report.bad_signatures.append(
                Reason(f"{path} ({kind}: {exc})", f"{shown_name(path)} ({kind})")
            )
            continue
        report.attestations_checked += 1
        report.signers[path] = fingerprint
        if fingerprint not in report.signer_fingerprints:
            report.signer_fingerprints.append(fingerprint)
        trusted = trusted_fps is None or fingerprint in trusted_fps
        if not trusted:
            report.signer_not_trusted.append(_line("{}", path))
        problem = (
            _subject_problem(statement, att, capsule_hashes)
            or _content_problem(
                statement, names, proof, chunks or (lambda n: (read(n),)), covered_copies, hashed
            )
            or _run_id_problem(statement, subject_run_ids)
            or _members_statement_problem(statement, path, sig, report)
        )
        if problem:
            report.bad_subjects.append(_line("{} ({})", path, _said(problem)))
            continue
        if trusted:
            report.signed_members.update(
                m for m in (path, cert_path, detached) if isinstance(m, str)
            )
        if not isinstance(statement, dict):
            continue
        predicate_type = statement.get("predicateType")
        if predicate_type == PREDICATE_RUN:
            run_id = _predicate_run_id(statement)
            signed_runs.append(
                _SignedRun(run_id, frozenset(_statement_digests(statement)), covered_copies[-1])
            )
            if run_id and run_id not in report.signed_run_ids:
                report.signed_run_ids.append(run_id)
            predicate = statement.get("predicate")
            if isinstance(predicate, dict):
                if "members_statement" in predicate:
                    report.members_statement_promised = True
                report.seal_notes.extend(seal_notes_of(predicate))
                report.run_predicates.append(predicate)
                if trusted:
                    claims, misplaced = _carried_claims(predicate, covered_copies[-1])
                    report.carried.update(claims)
                    report.bad_subjects.extend(
                        _line("{} ({})", path, _said(why)) for why in misplaced
                    )
        elif predicate_type == PREDICATE_LINEAGE and trusted:
            report.signed_members.update(_lineage_candidates(statement, names))
        elif predicate_type == PREDICATE_BUNDLE_MEMBERS and trusted:
            report.members_predicate = statement["predicate"]
    if not signed_runs:
        # Every bundle the builders write signs one run statement per capsule. Without
        # one, the other statements vouch for no run, however good their signatures.
        report.errors.append("no verified run attestation — the bundle binds no run")
    if why := envelopes.over():
        report.errors.append(why)
    report.bad_subjects.extend(_unsigned_claims(manifest, signed_runs))
    covered = set(covered_copies)

    def in_covered_copy(n: str) -> bool:
        if not n.startswith(_CAPSULE_COPY):
            return False
        own = n[: n.find("/", len(_CAPSULE_COPY)) + 1]  # "" for a file of no run's folder
        return _CAPSULE_COPY in covered or own in covered

    uncovered = sorted(
        n
        for n in names
        if n.startswith(_CAPSULE_COPY) and not n.endswith("/") and not in_covered_copy(n)
    )
    if uncovered:
        report.bad_subjects.append(
            _line(
                "{} file(s) under {} are not in a capsule copy that a "
                "verified run attestation signs (first: {})",
                len(uncovered),
                _CAPSULE_COPY,
                uncovered[0],
            )
        )
    if not report.signer_not_trusted:
        report.signed_members.update(n for n in names if in_covered_copy(n))
    return report


_DERIVED = "derived/"


def _carried_claims(
    predicate: dict[str, Any], copy_prefix: str
) -> tuple[dict[str, str], list[str]]:
    """``bundle_path`` -> digest for each file a run statement says it carries.

    Also returns why any claim is refused: a run may claim only ``derived/<path>``, or
    ``derived/<run_id>/<path>`` when its capsule copy is ``run-capsule/<run_id>/``. The
    run is taken from *copy_prefix*, the copy the statement's subject was checked against.
    """
    own = _DERIVED + copy_prefix.removeprefix(_CAPSULE_COPY)
    claims: dict[str, str] = {}
    misplaced: list[str] = []
    for item in _as_list(predicate.get("not_covered_by_seal")):
        if not isinstance(item, dict) or not isinstance(item.get("bundle_path"), str):
            continue
        claimed = item["bundle_path"]
        if claimed != f"{own}{item.get('path')}":
            misplaced.append(
                _line("carried file claim {!r} is not under its own run's {}", claimed, own)
            )
        claims[claimed] = str(item.get("sha256", ""))
    return claims, misplaced


def carried_claim_problems(
    carried: dict[str, str],
    *,
    names: set[str],
    digest_of: Callable[[str], str | None],
) -> list[str]:
    """Why the carried files do not match what the verified run statements sign; [] if they do.

    Every ``derived/`` member must be claimed, with the same digest, by a verified run
    statement, and every claim must be a ``derived/`` member that is in the bundle. Nothing
    else is carried. A claim under another name is refused whatever its digest.
    """
    problems: list[str] = []
    for path in sorted(carried):
        claimed = carried[path]
        if not path.startswith(_DERIVED) or ".." in path.split("/") or path.endswith("/"):
            problems.append(_line("carried file claim {!r} is outside derived/", path))
        elif path not in names:
            problems.append(
                _line("{} is named as carried by a run statement, but is absent", path)
            )
        elif digest_of(path) != claimed:
            problems.append(_line("{} differs from the digest its run statement signs", path))
    for name in sorted(names):
        if name.startswith(_DERIVED) and not name.endswith("/") and name not in carried:
            problems.append(
                _line("{} is not named by a verified run statement as carried", name)
            )
    return problems


def _lineage_candidates(statement: dict[str, Any], names: set[str]) -> set[str]:
    run_id = _predicate_run_id(statement)
    candidates = {"lineage-subgraph/edges.jsonl"}
    if run_id:
        candidates.add(f"lineage-subgraph/{run_id}/edges.jsonl")
    return candidates & names


def _members_statement_problem(
    statement: object, path: str, sig: dict[str, Any], report: BundleSignatureReport
) -> str:
    """Why a verified members statement is malformed or misplaced; "" when it is fine.

    The statement and its two files must sit at the fixed paths (never wherever the
    unsigned manifest points), there is at most one, its subject must be the digest
    of its ``members`` map, and ``members`` must map paths to ``sha256:`` digests.
    """
    if not isinstance(statement, dict):
        return ""
    if statement.get("predicateType") != PREDICATE_BUNDLE_MEMBERS:
        return ""
    if (path, sig.get("signature_path"), sig.get("certificate_path")) != (
        MEMBERS_ENVELOPE, MEMBERS_SIGNATURE, MEMBERS_CERTIFICATE,
    ):
        return (
            f"a members statement must be {MEMBERS_ENVELOPE} with {MEMBERS_SIGNATURE} "
            f"and {MEMBERS_CERTIFICATE}"
        )
    if report.members_predicate is not None:
        return "more than one members statement"
    predicate = statement.get("predicate")
    if not isinstance(predicate, dict):
        return "members statement has no predicate object"
    members = predicate.get("members")
    if not isinstance(members, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in members.items()
    ):
        return "members statement has no {path: sha256} members map"
    if not isinstance(predicate.get("manifest_core_sha256"), str):
        return "members statement has no manifest_core_sha256"
    if {_bare(members_digest(members))} != _statement_digests(statement):
        return "members statement subject ≠ the digest of its members map"
    return ""


_CAPSULE_COPY = "run-capsule/"


@dataclass(frozen=True)
class _SignedRun:
    """A run statement whose signature, subject and content all verified."""

    run_id: str | None
    digests: frozenset[str]
    copy_prefix: str


def _subject_label(entry: dict[str, Any]) -> str:
    label = entry.get("run_id") or entry.get("capsule_hash") or "?"
    return f"{label!s:.80}"


def _subject_claim_problem(entry: object, signed: dict[str, _SignedRun]) -> str:
    """Why one manifest ``subject`` entry is not a run a verified statement signs."""
    if not isinstance(entry, dict) or not isinstance(entry.get("capsule_hash"), str):
        return _line("manifest subject entry has no capsule_hash: {!r:.80}", entry)
    label = _run_id(_subject_label(entry))
    digest = _bare(entry["capsule_hash"])
    run = signed.get(digest)
    if run is None:
        return _line(
            "manifest subject {} is not covered by a verified signed run "
            "statement (manifest.json is unsigned; the run is not in the bundle's signatures)",
            label,
        )
    if "run_id" in entry and entry["run_id"] != run.run_id:
        return _line("manifest subject {}: run_id ≠ the run_id the run statement signs", label)
    path = entry.get("capsule_path_in_bundle")
    if path is not None and path != run.copy_prefix:
        return _line(
            "manifest subject {}: capsule_path_in_bundle {!r:.80} ≠ the capsule "
            "copy its signed run statement covers ({})",
            label,
            path,
            run.copy_prefix,
        )
    return ""


def _unsigned_claims(manifest: dict[str, Any], signed_runs: list[_SignedRun]) -> list[str]:
    """Runs ``manifest.json`` claims that no verified run statement signs.

    The manifest is unsigned, so the set of runs a bundle reports must be exactly
    the set its verified run statements sign. Every ``subject`` entry must match
    one (hash, ``run_id``, ``capsule_path_in_bundle``), no entry may repeat, and a
    legacy top-level ``run_id`` must be one of the signed run ids. (A signed run
    the manifest omits already fails in :func:`_subject_problem`.)
    """
    raw = manifest.get("subject")
    entries = raw if isinstance(raw, list) else [raw] if raw is not None else []
    signed: dict[str, _SignedRun] = {}
    for run in signed_runs:
        for digest in run.digests:
            signed.setdefault(digest, run)
    problems = [p for p in (_subject_claim_problem(e, signed) for e in entries) if p]
    seen: set[str] = set()
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("capsule_hash"), str):
            digest = _bare(entry["capsule_hash"])
            if digest in seen:
                label = _run_id(_subject_label(entry))
                problems.append(_line("manifest subject {} is listed more than once", label))
            seen.add(digest)
    if not entries and signed_runs:
        problems.append("manifest.json has no subject for the signed run statements")
    if "run_id" in manifest:
        top = manifest["run_id"]
        if not any(top == r.run_id for r in signed_runs):
            problems.append(
                _line(
                    "manifest run_id {!r:.80} is not a run any verified run statement signs",
                    _run_id(top),
                )
            )
    return problems


def _predicate_run_id(statement: dict[str, Any]) -> str | None:
    predicate = statement.get("predicate")
    run_id = predicate.get("run_id") if isinstance(predicate, dict) else None
    if isinstance(run_id, str) and run_id and "/" not in run_id and run_id not in (".", ".."):
        return run_id
    return None


def _statement_digests(statement: dict[str, Any]) -> set[str]:
    return {
        _bare(entry["digest"]["sha256"])
        for entry in _as_list(statement.get("subject"))
        if isinstance(entry, dict)
        and isinstance(entry.get("digest"), dict)
        and isinstance(entry["digest"].get("sha256"), str)
    }


def _content_problem(
    statement: object,
    names: set[str],
    read: Callable[[str], bytes],
    chunks: Callable[[str], Iterable[bytes]],
    covered_copies: list[str],
    hashed: dict[str, Any],
) -> str:
    """Why a signed subject does not match the bundle's own files; "" when it does.

    A run statement's subject must be the capsule root of its ``run-capsule/`` copy
    (``run-capsule/<run_id>/`` in a capsule-set bundle); on success that copy's prefix
    is appended to *covered_copies*. A lineage statement's subject must be the
    SHA-256 of its ``edges.jsonl``; a redaction statement's the ``chain_hash`` of the
    copy's ``redaction-proof.json``; an energy statement's the SHA-256 of its
    ``energy-receipts.jsonl``.

    *hashed* keeps what was computed from the bundle's files, failures too, so the
    same statement under many paths does not read them again.
    """
    if not isinstance(statement, dict):
        return ""
    predicate_type = statement.get("predicateType")
    digests = _statement_digests(statement)
    run_id = _predicate_run_id(statement)
    try:
        if predicate_type == PREDICATE_RUN:
            prefix = _CAPSULE_COPY
            copies = _once(hashed, "copy-index", lambda: _copy_index(names))
            if run_id and f"{_CAPSULE_COPY}{run_id}/" in copies:
                prefix = f"{_CAPSULE_COPY}{run_id}/"
            members = copies.get(prefix, [])
            if not members:
                return _line("the bundle has no capsule copy under {}", prefix)
            # One member at a time: the copy holds the run's outputs, of any size.
            roots = _once(
                hashed,
                prefix,
                lambda: {
                    _bare(root)
                    for root in roots_over_streams(
                        (n[len(prefix):], chunks(n)) for n in members
                    )
                },
            )
            if not digests & roots:
                return _line(
                    "the capsule copy under {} does not hash to the signed subject", prefix
                )
            covered_copies.append(prefix)
        elif predicate_type == PREDICATE_LINEAGE:
            candidates = [f"lineage-subgraph/{run_id}/edges.jsonl"] if run_id else []
            candidates.append("lineage-subgraph/edges.jsonl")
            present = [c for c in candidates if c in names]
            if len(present) != 1:
                return f"expected one lineage edges.jsonl for this run, found {len(present)}"
            if _once(hashed, present[0], lambda: _chunks_digest(chunks(present[0]))) not in digests:
                return _line("{} does not hash to the signed subject", present[0])
        elif predicate_type == PREDICATE_REDACTION:
            proof = _copied_file(statement, "redaction-proof.json", names)
            if proof is None:
                return "the capsule copy has no redaction-proof.json"
            chain_hash = _once(hashed, proof, lambda: _chain_hash(read(proof)))
            if chain_hash not in digests:
                return _line("the chain_hash in {} is not the signed subject", proof)
        elif predicate_type == PREDICATE_ENERGY:
            receipts = _copied_file(statement, "energy-receipts.jsonl", names)
            if receipts is None:
                return "the capsule copy has no energy-receipts.jsonl"
            if _once(hashed, receipts, lambda: _chunks_digest(chunks(receipts))) not in digests:
                return _line("{} does not hash to the signed subject", receipts)
    except (KeyError, ValueError, OSError, RecursionError) as exc:
        # The exception can quote a member or a value: the plain line has its type only.
        from novafabric.trust.novaseal._quoted import Reason  # noqa: PLC0415

        read_error = f"cannot read the signed content ({type(exc).__name__}"
        return Reason(f"{read_error}: {exc})", f"{read_error})")
    return ""


def _copy_index(names: set[str]) -> dict[str, list[str]]:
    """The files of each capsule copy: ``run-capsule/`` and every folder under it."""
    index: dict[str, list[str]] = {}
    for name in names:
        if not name.startswith(_CAPSULE_COPY):
            continue
        own = name[: name.find("/", len(_CAPSULE_COPY)) + 1]
        for prefix in filter(None, (_CAPSULE_COPY, own)):
            files = index.setdefault(prefix, [])
            if not name.endswith("/"):
                files.append(name)
    return index


def _once(hashed: dict[str, Any], key: str, compute: Callable[[], Any]) -> Any:
    """``compute()`` for *key* the first time, the same result or error after."""
    if key not in hashed:
        try:
            hashed[key] = compute()
        except (KeyError, ValueError, OSError, RecursionError) as exc:
            # Without the traceback, which would keep what was read alive.
            hashed[key] = exc.with_traceback(None)
    if isinstance(hashed[key], Exception):
        raise hashed[key]
    return hashed[key]


def _chain_hash(proof: bytes) -> str | None:
    """The proof's ``chain_hash``, or None when it records none: never "" to match."""
    recorded = json.loads(proof, object_pairs_hook=_unique_keys)
    value = recorded.get("chain_hash") if isinstance(recorded, dict) else None
    if not isinstance(value, str):
        return None
    value = _bare(value)
    return value if 0 < len(value) <= 128 else None


def _chunks_digest(chunks: Iterable[bytes]) -> str:
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(chunk)
    return digest.hexdigest()


def _copied_file(statement: dict[str, Any], name: str, names: set[str]) -> str | None:
    """The capsule-copy member a ``<run_id>/<name>`` statement subject refers to.

    The run id comes from the signed subject name: ``run-capsule/<run_id>/<name>`` in a
    capsule-set bundle, ``run-capsule/<name>`` in a single-capsule one.
    """
    candidates = [
        f"{_CAPSULE_COPY}{str(entry.get('name', '')).split('/')[0]}/{name}"
        for entry in _as_list(statement.get("subject"))
        if isinstance(entry, dict)
    ]
    candidates.append(_CAPSULE_COPY + name)
    return next((c for c in candidates if c in names), None)


def _subject_problem(statement: object, att: dict[str, Any], capsule_hashes: set[str]) -> str:
    """Why a verified statement's subject does not match the manifest; "" when it does."""
    if not isinstance(statement, dict):
        return "statement is not a JSON object"
    label = att.get("predicate_type")
    if label and statement.get("predicateType") != label:
        return "statement predicateType ≠ manifest entry"
    digests = set()
    for entry in _as_list(statement.get("subject")):
        digest = entry.get("digest") if isinstance(entry, dict) else None
        if not isinstance(digest, dict) or not isinstance(digest.get("sha256"), str):
            return "statement subject has no sha256 digest"
        digests.add(_bare(digest["sha256"]))
    expected = {_bare(h) for h in _as_list(att.get("subject_hashes")) if isinstance(h, str)}
    if not digests or digests != expected:
        return "statement subject ≠ manifest subject_hashes"
    if statement.get("predicateType") == PREDICATE_RUN and not digests <= capsule_hashes:
        return "run subject ≠ manifest subject.capsule_hash"
    return ""


# ── the whole recipe over one archive ──────────────────────────────────────────

#: ``signer_trust`` values. ``anchored``: every attestation verified under a key the
#: caller trusts (``--public-key`` or an operator trust list). ``unanchored``: no trust
#: anchor was given, so the signatures verify under the key the bundle itself ships —
#: proof of consistency, not of origin. ``untrusted``: an anchor was given and a signer
#: is not in it. ``none``: no attestation signature verified at all.
SignerTrust = Literal["anchored", "unanchored", "untrusted", "none"]


class BundleArchiveError(ValueError):
    """The archive is not a NovaFabric Evidence Bundle that can be verified."""


class BundleTooLargeError(BundleArchiveError):
    """The archive declares more uncompressed bytes or members than the caller allows."""


#: Default bounds for a verifier: the capsule copy is held in memory to recompute
#: its root, so an unbounded archive is an unbounded allocation (review
#: trust-evidence-15). ``nova verify`` and ``nova serve`` both apply them.
DEFAULT_MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
DEFAULT_MAX_MEMBERS = 100_000


@dataclass
class BundleVerification:
    """Outcome of the whole verification recipe over one Evidence Bundle archive.

    ``nova verify <bundle>.zip`` and ``POST /api/evidence/{bundle_id}/verify`` both
    build this with :func:`verify_bundle_archive`, so the two cannot disagree.
    """

    manifest: dict[str, Any]
    artifact_count: int
    modified: list[str]
    missing: list[str]
    unlisted: list[str]
    signatures: BundleSignatureReport
    anchored: bool
    has_timestamp_token: bool
    duplicate_members: list[str] = field(default_factory=list)
    #: Failures of the members statement check (ADR-0011 Amendment 7).
    member_problems: list[str] = field(default_factory=list)
    #: True when a verified members statement covers every member and the manifest.
    members_signed: bool = False
    #: Members no verified signature covers (legacy bundles; ``[]`` when signed).
    #: ``manifest.json`` is listed when its fields are not signed.
    unsigned_members: list[str] = field(default_factory=list)
    #: Listed artifacts that could not be read at all (encrypted, damaged). Each is also in
    #: ``modified``, so no verdict changes; this only lets a caller say "unreadable".
    unreadable: list[str] = field(default_factory=list)
    #: Why the archive does not have exactly one reading (:mod:`.zip_layout`).
    container_problems: list[str] = field(default_factory=list)
    #: Names that can land on one file when unpacked. A warning: no verdict depends on it.
    name_warnings: list[str] = field(default_factory=list)
    #: Capsule copies of a capture that stopped part way (``metadata.capture_incomplete``).
    incomplete_captures: list[str] = field(default_factory=list)
    #: The signed ``selection.json``: which listed runs the bundle holds and leaves out.
    #: ``None`` when there is none, or when it was not covered or not consistent (a
    #: member problem). Read it with :attr:`ok`, like every other field.
    selection: BundleSelection | None = None
    #: One line saying the bundle is a selection, or ``None`` when it does not say so.
    #: ``None`` does not mean the bundle holds every run.
    scope_note: str | None = None

    @property
    def digests_ok(self) -> bool:
        return not self.modified

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def no_extras(self) -> bool:
        return not self.unlisted and not self.duplicate_members

    @property
    def signature_ok(self) -> bool:
        """Every listed attestation is signed and its DSSE signature verifies."""
        s = self.signatures
        return s.attestations_checked > 0 and not s.bad_signatures and not s.unsigned

    @property
    def signed_content_ok(self) -> bool:
        """Every recipe step except the members statement check passed.

        Whether the files are the signed ones, not whether a capture finished:
        re-signing a bundle asks this.
        """
        return (
            self.digests_ok
            and self.complete
            and self.no_extras
            and self.signatures.ok
            and not self.container_problems
        )

    @property
    def ok(self) -> bool:
        """Every recipe step passed (and, when anchored, every signer is trusted),
        and every capsule copy is of a finished capture.

        A legacy bundle without a members statement can be ``ok`` with
        ``members_signed`` False; :attr:`fully_verified` is the stronger verdict.
        """
        return (
            self.signed_content_ok
            and not self.member_problems
            and not self.incomplete_captures
        )

    @property
    def fully_verified(self) -> bool:
        """``ok`` and every member and manifest field is covered by a signature."""
        return self.ok and self.members_signed

    @property
    def signer_trust(self) -> SignerTrust:
        if self.signatures.attestations_checked == 0:
            return "none"
        if not self.anchored:
            return "unanchored"
        return "untrusted" if self.signatures.signer_not_trusted else "anchored"

    def problems(self, *, quote_free_text: bool = True) -> list[str]:
        """One line per failed check, in recipe order — for an API ``errors`` list.

        *quote_free_text* False is for a caller that returns no text of the bundle's
        author: a name not in the form of a name, a quoted manifest value and an
        exception's message are left out.
        """
        from novafabric.trust.novaseal._quoted import plain_line  # noqa: PLC0415
        s = self.signatures
        out = list(self.container_problems)
        out += [_line("artifact modified: {}", p) for p in self.modified]
        out += [_line("artifact missing: {}", p) for p in self.missing]
        out += [_line("file not in manifest: {}", p) for p in self.unlisted]
        out += [_line("duplicate archive member: {}", p) for p in self.duplicate_members]
        if not s.manifest_hash_ok:
            out.append("manifest_hash does not match the manifest")
        out += [_line("bad signature: {}", _said(p)) for p in s.bad_signatures]
        out += [_line("unsigned attestation: {}", _said(p)) for p in s.unsigned]
        out += [_line("subject: {}", _said(p)) for p in s.bad_subjects]
        out += [_line("signer is not a trusted key: {}", _said(p)) for p in s.signer_not_trusted]
        out += list(s.errors)
        out += [_line("members: {}", _said(p)) for p in self.member_problems]
        out += self.incomplete_errors()
        # Plain ``str`` only: a caller may write these to a format that takes no subclass.
        return [str(p) if quote_free_text else plain_line(p) for p in out]

    def incomplete_errors(self) -> list[str]:
        """One line per capsule copy of a capture that stopped part way."""
        message = incomplete_capsule_message("marker")
        return [_line("{}: {}", copy, _said(message)) for copy in self.incomplete_captures]


def _members_check(
    manifest: dict[str, Any],
    report: BundleSignatureReport,
    digest_of: Callable[[str], str | None],
    names: set[str],
    size_of: Callable[[str], int],
) -> tuple[list[str], bool, list[str]]:
    """``(problems, members_signed, unsigned_members)`` for the members statement.

    With a verified statement every member but ``manifest.json`` and the statement's
    own three files must be listed with its digest, every listed member must be
    present, and ``manifest_core_sha256`` must match. Without one, a run statement
    that names one means it was stripped (a problem); otherwise the bundle is legacy
    and the members no verified signature covers are reported, not failed.
    """
    files = {n for n in names if not n.endswith("/")}
    predicate = report.members_predicate
    if predicate is None:
        if report.members_statement_promised:
            return (
                [
                    f"the run statement names a members statement ({MEMBERS_ENVELOPE}) but "
                    "no members statement verified — it was removed or replaced"
                ],
                False,
                [],
            )
        unsigned = sorted(files - report.signed_members - {"manifest.json"})
        return [], False, ["manifest.json", *unsigned]
    members: dict[str, str] = predicate["members"]
    expected = files - {"manifest.json"} - MEMBERS_STATEMENT_FILES
    problems = [
        _line("{} is not covered by the signed members statement", n)
        for n in sorted(expected - members.keys())
    ]
    problems += [
        _line("{} is listed in the signed members statement but missing from the bundle", n)
        for n in sorted(members.keys() - expected)
    ]
    problems += [
        _line("{} differs from the digest the members statement signs", n)
        for n in sorted(expected & members.keys())
        if digest_of(n) != members[n]
    ]
    if _canonical_manifest_hash(manifest_core(manifest)) != predicate["manifest_core_sha256"]:
        problems.append(
            "manifest.json fields differ from what the members statement signs "
            "(manifest_core_sha256)"
        )
    problems += _own_entry_problems(manifest, report.signers, members, digest_of, size_of)
    return problems, not problems, []


#: What a ``signatures[]`` entry says about its signer, so entries of one key agree on it.
#: Not ``signed_at``: a clock set back between two signatures makes honest times disagree.
_SIGNER_FACTS = ("signer_identity", "signature_algorithm")
#: ``signed_at`` as every builder writes it: free text there would read as a signed remark.
_SIGNED_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def _own_entry_problems(
    manifest: dict[str, Any],
    signers: dict[str, str],
    members: dict[str, str],
    digest_of: Callable[[str], str | None],
    size_of: Callable[[str], int],
) -> list[str]:
    """What is wrong in the manifest entries the members statement has about itself.

    It cannot sign them (:func:`manifest_core` drops them), so anybody can edit them.
    Everything in them but ``signed_at`` follows from signed or recomputed facts, and
    every release since the statement exists writes the same fields, so any other field or
    value was put there later. It is not repeated: nothing vouches for it. A builder that
    adds a field here must have it accepted here first.
    """
    expected: dict[str, list[dict[str, Any]]] = {
        "artifacts": [
            {
                "path": name,
                "size_bytes": size_of(name),
                "media_type": _media_type_for(name),
                "sha256": digest_of(name),
            }
            for name in sorted(MEMBERS_STATEMENT_FILES)
        ],
        "attestations": [{
            "path": MEMBERS_ENVELOPE,
            "predicate_type": PREDICATE_BUNDLE_MEMBERS,
            "subject_count": 1,
            "subject_hashes": [members_digest(members)],
            "envelope_format": "DSSE",
            "sha256": digest_of(MEMBERS_ENVELOPE),
            "signature_refs": [MEMBERS_SIGNATURE],
        }],
    }

    def as_text(items: list[dict[str, Any]]) -> list[str]:
        # As JSON text: Python holds ``true``, ``1`` and ``1.0`` for equal.
        return sorted(json.dumps(item, sort_keys=True) for item in items)

    problems = [
        f"the unsigned {key}[] entries of the members statement in manifest.json are not "
        "what its files give"
        for key, want in expected.items()
        if as_text([
            e
            for e in _as_list(manifest.get(key))
            if isinstance(e, dict)
            and isinstance(e.get("path"), str)
            and e["path"] in MEMBERS_STATEMENT_FILES
        ]) != as_text(want)
    ]
    return problems + _own_signature_entry_problems(manifest, signers)


def _own_signature_entry_problems(manifest: dict[str, Any], signers: dict[str, str]) -> list[str]:
    """The same for its ``signatures[]`` entry, compared with the signed ones of its key."""
    entries = [
        e
        for e in _as_list(manifest.get("signatures"))
        if isinstance(e, dict) and isinstance(e.get("envelope_path"), str)
    ]
    own = [e for e in entries if e["envelope_path"] in MEMBERS_STATEMENT_FILES]
    if len(own) != 1:
        return [f"manifest.json has {len(own)} signature entries for the members statement, not 1"]
    key = signers.get(MEMBERS_ENVELOPE)
    signed = [
        e
        for e in entries
        if e is not own[0] and key is not None and signers.get(e["envelope_path"]) == key
    ]
    unsigned = f"the unsigned manifest entry of {MEMBERS_ENVELOPE}"
    problems = [
        f"{unsigned} states another {fact} than the signed entries of the same key"
        for fact in _SIGNER_FACTS
        if signed and all(own[0].get(fact) != e.get(fact) for e in signed)
    ]
    # The two member paths are held to fixed values by :func:`_members_statement_problem`.
    known = {"envelope_path", "signature_path", "certificate_path", "signed_at", *_SIGNER_FACTS}
    if own[0].keys() != known:
        problems.append(f"{unsigned} does not have exactly the fields a builder writes")
    signed_at = own[0].get("signed_at")
    if not isinstance(signed_at, str) or not _SIGNED_AT.fullmatch(signed_at):
        problems.append(f"{unsigned} has a signed_at that is not a UTC time")
    return problems


def _selection_check(
    names: set[str],
    read: Callable[[str], bytes],
    size: Callable[[str], int],
    signed_run_ids: Sequence[str],
    *,
    members_signed: bool,
) -> tuple[BundleSelection | None, list[str]]:
    """``(declaration, problems)`` for ``selection.json``; ``(None, [])`` without one.

    Only the members statement covers the file, so without a verified one it could be
    anybody's text, and is not read.
    """
    if SELECTION_FILENAME not in names:
        return None, []
    if not members_signed:
        return None, [f"{SELECTION_FILENAME} is not covered by a verified signature"]
    if size(SELECTION_FILENAME) > MAX_DOCUMENT_BYTES:
        return None, [f"{SELECTION_FILENAME} is larger than {MAX_DOCUMENT_BYTES} bytes"]
    try:
        data = read(SELECTION_FILENAME)
        check_json_size(data)
        selection = parse_selection(data)
    except SelectionError as exc:
        return None, [str(exc)]
    except ValueError as exc:
        return None, [f"{SELECTION_FILENAME}: {exc}"]
    problems = selection.problems(signed_run_ids)
    return (None if problems else selection), problems


def _one_reading_problem(document: bytes) -> str:
    """Why the JSON *document* cannot be read one way; "" when it can, or is not JSON."""
    try:
        json.loads(document, object_pairs_hook=_unique_keys)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return ""
    except RepeatedKeyError:
        return "has a repeated key"
    except ValueError:
        # The one other refusal of ``json.loads``; nothing after the number was looked at.
        return f"holds an integer of more than {sys.get_int_max_str_digits()} digits"
    return ""


def _incomplete_captures(
    copies: list[str],
    read: Callable[[str], bytes],
    names: set[str],
    size: Callable[[str], int],
    errors: list[str],
    records: _ParseBudget,
) -> list[str]:
    """The *copies* whose ``capsule.yaml`` or signed manifest is marked incomplete.

    A signed manifest over the parse limits is not parsed and is added to *errors*.
    """
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        signed_capture_incomplete,
    )
    from novafabric.trust.novaseal.envelope import extract_payload  # noqa: PLC0415

    def too_large(member: str) -> str:
        if size(member) > MAX_DOCUMENT_BYTES:
            return f"is larger than {MAX_DOCUMENT_BYTES} bytes"
        if why := records.over():
            return why
        data = read(member)
        try:
            records.take(data)
            records.scan(data)
            # Checked first: a document with no one reading is refused, never passed over
            # as one whose payload cannot be read.
            if why := _one_reading_problem(data):
                return why
            try:
                payload = extract_payload(data)
            except Exception:  # noqa: BLE001 -- an unreadable envelope is not marked
                return ""
            records.scan(payload)
        except ValueError as exc:
            return str(exc)
        return _one_reading_problem(payload)

    marks = (
        ("capsule.yaml", manifest_bytes_mark_incomplete),
        (".seal/manifest.dsse", signed_capture_incomplete),
    )
    found: list[str] = []
    for copy in sorted(set(copies)):
        for name, marked in marks:
            member = copy + name
            # A member that cannot be read has already failed the content check.
            if member not in names:
                continue
            why = too_large(member) if name == ".seal/manifest.dsse" else ""
            if why:
                errors.append(_line("{} {}; not checked", member, _said(why)))
            elif marked(read(member)):
                found.append(copy)
                break
    return found


#: What reading a damaged member raises: a bad CRC or header, a corrupt deflate,
#: LZMA or bzip2 stream (``OSError``), a truncated one, an unsupported compression
#: method (``NotImplementedError``, a ``RuntimeError``) or an encrypted entry. The
#: verifier reports it, never crashes on it.
def _zstd_errors() -> tuple[type[BaseException], ...]:
    """``ZstdError`` where the standard library has Zstandard (Python 3.14)."""
    try:
        module = importlib.import_module("compression.zstd")
    except ImportError:
        return ()
    return (module.ZstdError,)


MEMBER_READ_ERRORS: Final[tuple[type[BaseException], ...]] = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    RuntimeError,
    OSError,
    # ``ZipFile.open`` decodes the member's name again, from its local header.
    UnicodeDecodeError,
    *_zstd_errors(),
)

#: What opening the archive itself raises for one that cannot be read: not a ZIP, a
#: newer format version, a member name that is not the UTF-8 it claims, or an
#: unreadable file.
ARCHIVE_OPEN_ERRORS: Final[tuple[type[BaseException], ...]] = (
    zipfile.BadZipFile,
    NotImplementedError,
    UnicodeDecodeError,
    OSError,
)


#: The methods a sized read inflates in steps on every Python, and the only ones the
#: builders write (:mod:`.zip_layout` fails a bundle that uses another).
_STEPPED_METHODS: Final = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)


def open_member(zf: zipfile.ZipFile, member: str | zipfile.ZipInfo) -> IO[bytes]:
    """Open a stored or deflated member; read it only with a size.

    Raises:
        NotImplementedError: another compression method.
    """
    info = zf.getinfo(member) if isinstance(member, str) else member
    if info.compress_type not in _STEPPED_METHODS:
        raise NotImplementedError(f"compression method {info.compress_type} is not read")
    return zf.open(info)


def read_member(zf: zipfile.ZipFile, member: str | zipfile.ZipInfo) -> bytes:
    """A whole member, inflating about no more than the size the index declares.

    ``zf.read`` inflates the whole stream and only then cuts it to that size, so a
    member that understates its size costs what it really holds. A sized read
    inflates in steps and stops there.
    """
    info = zf.getinfo(member) if isinstance(member, str) else member
    with open_member(zf, info) as handle:
        return handle.read(info.file_size + 1)


def _member_digest(zf: zipfile.ZipFile, name: str) -> str | None:
    """``sha256:`` of a member, or None when it cannot be read.

    None, never a string: nothing a manifest declares may equal it.
    """
    digest = hashlib.sha256()
    try:
        with open_member(zf, name) as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except MEMBER_READ_ERRORS:
        return None
    return "sha256:" + digest.hexdigest()


def _member_reader(zf: zipfile.ZipFile) -> Callable[[str], bytes]:
    """:func:`read_member` that raises ``ValueError`` for a damaged member, which every
    signature and subject check already reports as a problem."""

    def read(name: str) -> bytes:
        try:
            return read_member(zf, name)
        except MEMBER_READ_ERRORS as exc:
            raise ValueError(f"{name}: damaged archive member ({type(exc).__name__})") from exc

    return read


def _member_chunks(zf: zipfile.ZipFile) -> Callable[[str], Iterator[bytes]]:
    """A member in pieces, raising as :func:`_member_reader` does for a damaged one."""

    def chunks(name: str) -> Iterator[bytes]:
        try:
            with open_member(zf, name) as handle:
                yield from iter(lambda: handle.read(1 << 20), b"")
        except MEMBER_READ_ERRORS as exc:
            raise ValueError(f"{name}: damaged archive member ({type(exc).__name__})") from exc

    return chunks


def _check_member_offsets(zf: zipfile.ZipFile) -> None:
    """Refuse an index that places a member outside the file.

    Seeking there raises ``OSError`` or ``ValueError``, depending on the offset and on
    what holds the archive, so it is checked before anything seeks.
    """
    for info in zf.infolist():
        if not 0 <= info.header_offset < zf.start_dir:
            raise BundleArchiveError(
                f"the ZIP index places member {info.filename!r} outside the archive"
            )


def check_declared_size(
    zf: zipfile.ZipFile, max_uncompressed_bytes: int | None, max_members: int | None
) -> None:
    """Refuse on what the ZIP index declares, inflating nothing.

    :func:`verify_bundle_archive` does this itself. A caller that reads any member
    before calling it must call this first.

    Raises:
        BundleTooLargeError: too many members or declared bytes.
    """
    infos = zf.infolist()
    if max_members is not None and len(infos) > max_members:
        raise BundleTooLargeError(f"the archive has {len(infos)} members (limit {max_members})")
    if max_uncompressed_bytes is not None:
        total = sum(i.file_size for i in infos)
        if total > max_uncompressed_bytes:
            raise BundleTooLargeError(
                f"the archive declares {total} uncompressed bytes "
                f"(limit {max_uncompressed_bytes})"
            )


#: Upper bound on ``manifest.json``, declared and inflated. A ~300 KB archive can
#: inflate to hundreds of MB of whitespace; nothing reads the manifest whole.
MAX_MANIFEST_BYTES = 64 * 1024 * 1024

#: Upper bound on the nesting of ``manifest.json``, the browser verifier's too. Built
#: manifests stay under ten. It has to be checked, not only caught: a value the parser
#: accepts can still be too deep for ``json.dumps`` and ``repr`` later in the recipe.
MAX_MANIFEST_DEPTH = 200

#: :data:`MAX_DOCUMENT_VALUES` for ``manifest.json``, which lists every member: a full
#: one is some 1,500,000.
MAX_MANIFEST_VALUES: Final = 4_000_000


def _nested_deeper_than(value: object, limit: int) -> bool:
    """Whether *value* holds anything more than *limit* containers down, without recursing."""
    level = [value]
    for _ in range(limit + 1):
        level = [
            child
            for node in level
            if isinstance(node, (dict, list))
            for child in (node.values() if isinstance(node, dict) else node)
        ]
        if not level:
            return False
    return True


def read_bundle_manifest(zf: zipfile.ZipFile) -> dict[str, Any]:
    """``manifest.json`` of an open bundle, parsed, never read past :data:`MAX_MANIFEST_BYTES`.

    The one way the verifier and ``nova serve``'s list/detail routes read it.

    Raises:
        BundleArchiveError: no ``manifest.json``, or it is not a JSON object, or the
            ZIP index places a member outside the file.
        BundleTooLargeError: it declares, or inflates to, more than the bound.
    """
    _check_member_offsets(zf)
    limit = MAX_MANIFEST_BYTES
    try:
        info = zf.getinfo("manifest.json")
    except KeyError:
        raise BundleArchiveError(
            "the archive has no manifest.json — not an Evidence Bundle"
        ) from None
    if info.file_size > limit:
        raise BundleTooLargeError(
            f"manifest.json declares {info.file_size} bytes (limit {limit})"
        )
    try:
        with open_member(zf, info) as handle:
            raw = handle.read(limit + 1)
    except MEMBER_READ_ERRORS as exc:
        raise BundleArchiveError(f"manifest.json is damaged: {type(exc).__name__}") from exc
    if len(raw) > limit:
        raise BundleTooLargeError(f"manifest.json is larger than {limit} bytes")
    too_deep = "manifest.json is nested too deeply"
    try:
        # The depth is judged on the parsed value below.
        check_json_size(raw, MAX_MANIFEST_VALUES, sys.maxsize)
    except ValueError as exc:
        raise BundleArchiveError(f"manifest.json {exc}") from exc
    try:
        manifest = json.loads(raw, object_pairs_hook=_unique_keys)
    except ValueError as exc:
        raise BundleArchiveError(
            f"manifest.json is not valid JSON: {exc}"
        ) from without_document(exc)
    except RecursionError as exc:
        raise BundleArchiveError(too_deep) from exc
    if _nested_deeper_than(manifest, MAX_MANIFEST_DEPTH):
        raise BundleArchiveError(too_deep)
    if not isinstance(manifest, dict):
        raise BundleArchiveError("manifest.json is not a JSON object")
    return manifest


def _duplicates(listed: list[str]) -> list[str]:
    seen: set[str] = set()
    dupes: set[str] = set()
    for name in listed:
        (dupes if name in seen else seen).add(name)
    return sorted(dupes)


def verify_bundle_archive(
    zf: zipfile.ZipFile,
    *,
    trusted_public_pems: Sequence[bytes] = (),
    max_uncompressed_bytes: int | None = None,
    max_members: int | None = None,
) -> BundleVerification:
    """Run the bundle's whole verification recipe over an open archive.

    Recomputes every listed artifact digest, flags missing, unlisted and duplicate
    members, and runs :func:`verify_bundle_signatures` (``manifest_hash``, DSSE
    signatures, subjects recomputed from the bundle's own content). With
    *trusted_public_pems* every signer must be one of those keys; without them the
    result's ``signer_trust`` is ``unanchored``.

    An archive with bytes no listed member accounts for, a ZIP comment, or a member
    header that differs from the central directory fails: it can be read two ways.

    A duplicate member name fails: ``zipfile`` reads the last entry of that name and
    other unzip tools may extract the first, so the bytes verified need not be the
    bytes a recipient sees.

    Raises:
        BundleArchiveError: no ``manifest.json``, or it is not a JSON object, or the
            ZIP index places a member outside the file.
        BundleTooLargeError: the archive exceeds *max_uncompressed_bytes* (sum of
            declared member sizes) or *max_members*, or ``manifest.json`` exceeds
            :data:`MAX_MANIFEST_BYTES`.
    """
    # Read once: a generator that yields no key is true, and would count as a trust list.
    trusted_public_pems = tuple(trusted_public_pems)
    check_declared_size(zf, max_uncompressed_bytes, max_members)
    manifest = read_bundle_manifest(zf)  # first: it refuses offsets nothing may seek to
    container_problems = layout_problems(zf)
    listed = zf.namelist()
    names = set(listed)

    raw_artifacts = _as_list(manifest.get("artifacts"))
    artifacts = [a for a in raw_artifacts if isinstance(a, dict)]
    digests: dict[str, str | None] = {}

    def digest_of(name: str) -> str | None:
        # Each member is hashed once, for the artifact and the members checks alike.
        if name not in digests:
            digests[name] = _member_digest(zf, name)
        return digests[name]

    modified: list[str] = []
    unreadable: list[str] = []
    missing: list[str] = []
    for art in artifacts:
        rel = str(art.get("path", ""))
        if rel not in names:
            missing.append(rel)
            continue
        actual = digest_of(rel)
        if actual is None:
            unreadable.append(rel)
        if actual is None or actual != art.get("sha256", ""):
            modified.append(rel)
    # An addition is a modification too: a file the manifest never accounted for fails.
    unlisted = sorted(names - {str(a.get("path", "")) for a in artifacts} - {"manifest.json"})
    read = _member_reader(zf)
    records = _record_budget()
    signatures = verify_bundle_signatures(
        manifest, read, names, trusted_public_pems=trusted_public_pems,
        chunks=_member_chunks(zf),
        size=lambda name: zf.getinfo(name).file_size,
        records=records,
    )
    incomplete = _incomplete_captures(
        signatures.capsule_copies,
        read,
        names,
        lambda name: zf.getinfo(name).file_size,
        signatures.errors,
        records,
    )
    has_token = "manifest.dsse.tsr" in names and zf.getinfo("manifest.dsse.tsr").file_size > 0
    member_problems, members_signed, unsigned_members = _members_check(
        manifest, signatures, digest_of, names, lambda name: zf.getinfo(name).file_size
    )
    member_problems = member_problems + carried_claim_problems(
        signatures.carried, names=names, digest_of=digest_of
    )
    selection, selection_problems = _selection_check(
        names,
        read,
        lambda name: zf.getinfo(name).file_size,
        signatures.signed_run_ids,
        members_signed=members_signed,
    )
    scope_note = selection.note() if selection is not None else None
    if scope_note is None and members_signed and CURATION_FILENAME in names:
        scope_note = CURATED_NOTE
    return BundleVerification(
        manifest=manifest,
        artifact_count=len(raw_artifacts),
        modified=modified,
        unreadable=unreadable,
        missing=missing,
        unlisted=unlisted,
        signatures=signatures,
        anchored=bool(trusted_public_pems),
        has_timestamp_token=has_token,
        duplicate_members=_duplicates(listed),
        member_problems=member_problems + selection_problems,
        members_signed=members_signed,
        selection=selection,
        scope_note=scope_note,
        unsigned_members=unsigned_members,
        container_problems=container_problems,
        name_warnings=name_warnings(zf),
        incomplete_captures=incomplete,
    )


# ── operator trust list ────────────────────────────────────────────────────────

_PEM_BLOCK = re.compile(rb"-----BEGIN PUBLIC KEY-----\r?\n.+?-----END PUBLIC KEY-----", re.DOTALL)
#: Bounds on the operator trust list: it is configuration, not data.
MAX_TRUSTED_KEYS_BYTES = 1 << 20
MAX_TRUSTED_KEYS = 256
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)


class TrustedKeysError(Exception):
    """The configured evidence-signer trust list is missing, unreadable or malformed.

    A configured anchor that cannot be used is an error, never a silent downgrade to
    "no anchor": that would turn an operator's pinning into ``unanchored``.
    """


def _read_trust_list(path: Path) -> bytes:
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except OSError as exc:
        raise TrustedKeysError(f"cannot open the evidence trust list {path}: {exc}") from exc
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise TrustedKeysError(f"the evidence trust list {path} is not a regular file")
        os.set_blocking(fd, True)
        data = handle.read(MAX_TRUSTED_KEYS_BYTES + 1)
    if len(data) > MAX_TRUSTED_KEYS_BYTES:
        raise TrustedKeysError(
            f"the evidence trust list {path} is larger than {MAX_TRUSTED_KEYS_BYTES} bytes"
        )
    return data


def load_trusted_public_keys(path: Path) -> list[bytes]:
    """Parse a PEM file holding one or more Ed25519 ``PUBLIC KEY`` blocks.

    The format is what ``nova verify --public-key`` takes, concatenated. The file is
    opened non-blocking and must be a regular file, so a FIFO never hangs the caller,
    and at most :data:`MAX_TRUSTED_KEYS_BYTES` are read. A link is followed: the list
    is operator configuration, often mounted through one (Kubernetes secrets).

    Raises:
        TrustedKeysError: missing, not a regular file, too large, holding no key, too
            many keys, or a block that is not an Ed25519 public key.
    """
    blocks: list[bytes] = _PEM_BLOCK.findall(_read_trust_list(path))
    if not blocks:
        raise TrustedKeysError(f"the evidence trust list {path} holds no PUBLIC KEY block")
    if len(blocks) > MAX_TRUSTED_KEYS:
        raise TrustedKeysError(
            f"the evidence trust list {path} holds {len(blocks)} keys (limit {MAX_TRUSTED_KEYS})"
        )
    for i, block in enumerate(blocks, 1):
        try:
            key = serialization.load_pem_public_key(block)
        except (ValueError, UnsupportedAlgorithm) as exc:
            raise TrustedKeysError(f"{path}: key {i} is not a valid public key ({exc})") from exc
        if not isinstance(key, Ed25519PublicKey):
            raise TrustedKeysError(
                f"{path}: key {i} is not an Ed25519 key; Evidence Bundles are signed with Ed25519"
            )
    return blocks
