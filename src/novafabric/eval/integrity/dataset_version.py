"""Eval-dataset version integrity: walk a signed, append-only version chain (ADR-0154 D4 / NF-226).

A score should name exactly which frozen dataset version it ran against. NF-226 records that as an
append-only chain of entries ``{version, dataset_hash, split_hash, supersedes, effective_at, sig}``
and asks a verifier to walk it, resolve the score's ``dataset_version_ref`` to exactly one signed
entry, and flag a **split swap**: the same ``version`` published twice with different
``split_hash`` values, so two runs that both cite "v3" scored different test splits.

This first slice verifies a chain **document** (a JSON array of entries). It does not read the
chain from a capsule: the ``facets.dataset_version_integrity`` capsule facet stays future design
until a facet is registered for it.

Checks, each reported as a named finding:

- ``split_swap`` / ``dataset_swap`` / ``duplicate_version`` — a version that appears more than once
  (different split, same split but different dataset, or the same hashes again).
- ``multiple_roots`` / ``broken_link`` / ``fork`` — the ``supersedes`` links must form one line:
  one first entry with ``supersedes: null``, every later entry superseding an *earlier* version,
  and no version superseded twice.
- ``effective_at_out_of_order`` — ``effective_at`` must not go backwards in append order.
- ``unsigned_entry`` / ``bad_signature`` — with a public key, every entry's Ed25519 signature over
  its canonical bytes (the entry without ``sig``) must verify.
- ``ref_unresolved`` / ``ref_ambiguous`` — the cited version must match exactly one entry.
- ``empty_chain``.

The verdict never claims more than was checked: without a public key the signatures are not
checked and the status is ``unverified``, never ``verified``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any, Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator

from novafabric._decode_error import without_document
from novafabric.trust.keyring import sign_payload, verify_sig

#: The evaluation-integrity honesty line the NF-221-230 spec makes normative. A model
#: field, not a CLI-only print, so ``--json`` carries it too.
HONESTY_LINE: str = (
    "NovaFabric checks the dataset-version chain it was given. It does not hash the dataset "
    "or its splits itself, and it does not run the eval."
)

#: A pydantic Field pattern, compiled by pydantic-core's Rust regex: end-of-string is ``\z``
#: there (``\Z`` is a SchemaError at import). Do not reuse it with Python's ``re`` before 3.14.
_SHA256_RE = r"^sha256:[0-9a-f]{64}\z"

#: Upper bound on entries in one chain document (bounded work per verify).
MAX_ENTRIES = 10_000

Status = Literal["verified", "unverified", "failed"]
FindingCode = Literal[
    "empty_chain",
    "split_swap",
    "dataset_swap",
    "duplicate_version",
    "multiple_roots",
    "broken_link",
    "fork",
    "effective_at_out_of_order",
    "unsigned_entry",
    "bad_signature",
    "ref_unresolved",
    "ref_ambiguous",
]


class ChainError(ValueError):
    """The chain document is not a well-formed list of dataset-version entries."""


class VersionSignature(BaseModel):
    """Ed25519 signature over an entry's canonical bytes (base64url, as ``trust.keyring``)."""

    model_config = ConfigDict(extra="forbid")

    alg: Literal["ed25519"] = "ed25519"
    key_id: str = Field(min_length=1, max_length=256)
    value: str = Field(min_length=1, max_length=512)


class DatasetVersionEntry(BaseModel):
    """One append-only entry of an NF-226 dataset-version chain."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=256)
    dataset_hash: str = Field(pattern=_SHA256_RE)
    split_hash: str = Field(pattern=_SHA256_RE)
    supersedes: str | None = Field(default=None, min_length=1, max_length=256)
    effective_at: str
    sig: VersionSignature | None = None

    @field_validator("effective_at")
    @classmethod
    def _aware_timestamp(cls, value: str) -> str:
        parsed = _parse_time(value)
        if parsed is None:
            raise ValueError(
                f"effective_at must be an ISO 8601 timestamp with a UTC offset: {value!r}"
            )
        return value

    def effective(self) -> datetime:
        parsed = _parse_time(self.effective_at)
        if parsed is None:  # unreachable after validation; never compare a naive time
            raise ValueError(
                f"effective_at is not a timestamp with an offset: {self.effective_at!r}"
            )
        return parsed


class Finding(BaseModel):
    code: FindingCode
    entry_index: int | None = None
    version: str | None = None
    detail: str


class DatasetVersionReport(BaseModel):
    """Outcome of one chain verification."""

    status: Status
    entries: int = Field(ge=0)
    #: The one version nothing supersedes, when the chain is a clean line.
    head: str | None
    ref: str | None
    resolved_index: int | None
    #: The version that superseded the cited one, if any (citing an older version is allowed).
    superseded_by: str | None
    signatures_checked: bool
    findings: list[Finding]
    honesty_line: str = HONESTY_LINE


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ChainError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def parse_chain(raw: str | bytes) -> list[DatasetVersionEntry]:
    """Parse a chain document: a JSON array of entries, duplicate keys refused."""
    try:
        doc = json.loads(raw, object_pairs_hook=_reject_duplicate_keys)
    except ChainError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ChainError(f"not valid JSON: {exc}") from without_document(exc)
    if not isinstance(doc, list):
        raise ChainError("the chain document must be a JSON array of entries")
    if len(doc) > MAX_ENTRIES:
        raise ChainError(f"the chain has {len(doc)} entries; at most {MAX_ENTRIES} are read")
    entries: list[DatasetVersionEntry] = []
    for index, item in enumerate(doc):
        if not isinstance(item, dict):
            raise ChainError(f"entry {index} is not a JSON object")
        try:
            entries.append(DatasetVersionEntry.model_validate(item))
        except ValueError as exc:
            raise ChainError(f"entry {index} is invalid: {exc}") from exc
    return entries


def entry_signing_bytes(entry: DatasetVersionEntry) -> bytes:
    """Canonical bytes an entry's signature covers: sorted-key compact JSON without ``sig``."""
    payload = entry.model_dump(mode="json", exclude={"sig"})
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sign_entry(
    entry: DatasetVersionEntry, private_key: Ed25519PrivateKey, key_id: str
) -> DatasetVersionEntry:
    """A copy of *entry* carrying an Ed25519 signature over :func:`entry_signing_bytes`."""
    value = sign_payload(private_key, entry_signing_bytes(entry))
    return entry.model_copy(update={"sig": VersionSignature(key_id=key_id, value=value)})


def _duplicates(entries: Sequence[DatasetVersionEntry]) -> list[Finding]:
    findings: list[Finding] = []
    first: dict[str, DatasetVersionEntry] = {}
    for index, entry in enumerate(entries):
        earlier = first.get(entry.version)
        if earlier is None:
            first[entry.version] = entry
            continue
        if entry.split_hash != earlier.split_hash:
            code: FindingCode = "split_swap"
            detail = (
                f"version {entry.version!r} is published again with a different split_hash "
                f"({earlier.split_hash} then {entry.split_hash})"
            )
        elif entry.dataset_hash != earlier.dataset_hash:
            code = "dataset_swap"
            detail = (
                f"version {entry.version!r} is published again with a different dataset_hash "
                f"({earlier.dataset_hash} then {entry.dataset_hash})"
            )
        else:
            code = "duplicate_version"
            detail = f"version {entry.version!r} is published more than once"
        findings.append(
            Finding(code=code, entry_index=index, version=entry.version, detail=detail)
        )
    return findings


def _links(
    entries: Sequence[DatasetVersionEntry],
) -> tuple[list[Finding], dict[str, str]]:
    findings: list[Finding] = []
    superseded_by: dict[str, str] = {}
    seen: set[str] = set()
    roots = 0
    previous: datetime | None = None
    for index, entry in enumerate(entries):
        target = entry.supersedes
        if target is None:
            roots += 1
            if roots > 1:
                findings.append(
                    Finding(
                        code="multiple_roots",
                        entry_index=index,
                        version=entry.version,
                        detail=f"entry {index} starts a second chain (supersedes is null)",
                    )
                )
        elif target not in seen:
            findings.append(
                Finding(
                    code="broken_link",
                    entry_index=index,
                    version=entry.version,
                    detail=f"entry {index} supersedes {target!r}, which no earlier entry "
                    "publishes",
                )
            )
        elif target in superseded_by:
            findings.append(
                Finding(
                    code="fork",
                    entry_index=index,
                    version=entry.version,
                    detail=f"{target!r} is superseded twice "
                    f"(by {superseded_by[target]!r} and by {entry.version!r})",
                )
            )
        else:
            superseded_by[target] = entry.version
        moment = entry.effective()
        if previous is not None and moment < previous:
            findings.append(
                Finding(
                    code="effective_at_out_of_order",
                    entry_index=index,
                    version=entry.version,
                    detail=f"entry {index} takes effect before the entry appended before it",
                )
            )
        previous = moment
        seen.add(entry.version)
    return findings, superseded_by


def _signatures(
    entries: Sequence[DatasetVersionEntry],
    public_key: Ed25519PublicKey,
    check: Callable[[], None] | None,
) -> list[Finding]:
    findings: list[Finding] = []
    for index, entry in enumerate(entries):
        if check is not None:
            check()
        if entry.sig is None:
            findings.append(
                Finding(
                    code="unsigned_entry",
                    entry_index=index,
                    version=entry.version,
                    detail=f"entry {index} carries no signature",
                )
            )
        elif not verify_sig(public_key, entry.sig.value, entry_signing_bytes(entry)):
            findings.append(
                Finding(
                    code="bad_signature",
                    entry_index=index,
                    version=entry.version,
                    detail=f"entry {index}'s signature does not verify under the given key",
                )
            )
    return findings


def verify_chain(
    entries: Sequence[DatasetVersionEntry],
    *,
    ref: str | None = None,
    public_key: Ed25519PublicKey | None = None,
    check: Callable[[], None] | None = None,
) -> DatasetVersionReport:
    """Walk *entries* (append order) and report every finding; never raises on content.

    *check* is called before each signature, for a caller that has a deadline.
    """
    findings: list[Finding] = []
    if not entries:
        findings.append(Finding(code="empty_chain", detail="the chain has no entries"))
    findings.extend(_duplicates(entries))
    link_findings, superseded_by = _links(entries)
    findings.extend(link_findings)
    if public_key is not None:
        findings.extend(_signatures(entries, public_key, check))

    resolved_index: int | None = None
    if ref is not None:
        matches = [i for i, e in enumerate(entries) if e.version == ref]
        if not matches:
            findings.append(
                Finding(
                    code="ref_unresolved",
                    version=ref,
                    detail=f"no entry publishes version {ref!r}",
                )
            )
        elif len(matches) > 1:
            findings.append(
                Finding(
                    code="ref_ambiguous",
                    version=ref,
                    detail=f"version {ref!r} matches {len(matches)} entries, not exactly one",
                )
            )
        else:
            resolved_index = matches[0]

    heads = [e.version for e in entries if e.version not in superseded_by]
    head = heads[0] if len(heads) == 1 and not findings else None

    status: Status
    if findings:
        status = "failed"
    elif public_key is None:
        status = "unverified"
    else:
        status = "verified"
    return DatasetVersionReport(
        status=status,
        entries=len(entries),
        head=head,
        ref=ref,
        resolved_index=resolved_index,
        superseded_by=superseded_by.get(ref) if ref is not None else None,
        signatures_checked=public_key is not None,
        findings=findings,
    )
