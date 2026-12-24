# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Insurability-classification evidence — ADR-0170 P4 (NF-390, D4).

``risk_transfer.insurability`` maps each recorded risk signal to
``affirmative | silent | excluded | unknown`` against a coverage map that
someone **declared** (``{coverage_map_ref, classifications: [{signal, class,
basis_ref}]}``, spec §4.3). It is evidence for an insurability review. It
**decides nothing** (ADR-0170 I-4).

How a class is chosen, and why NovaFabric never chooses one itself:

- A signal the declared map names gets the class the map declares for it,
  copied verbatim. ``basis_ref`` is the ``sha256`` of that map entry in
  canonical JSON (:meth:`CoverageMapEntry.canonical_bytes`), so anyone holding
  the map can check which entry produced the class. A ``clause_ref`` the entry
  declares (a digest of the policy wording) is carried through unchanged.
- A signal the map does not name is ``unknown``, with no ``basis_ref``.
  ``unknown`` says *the declared map is silent about this signal in the sense
  that it does not list it* — it is **not** the coverage term "silent" (a
  policy that neither grants nor excludes a peril), which only the map's
  author can declare. Inferring ``silent`` or ``excluded`` from absence would
  be NovaFabric deciding coverage.
- A declared map may not itself declare ``unknown``: that class is reserved
  for "not in the map", so the two cannot be confused in the record.

Inputs are fail-closed: an unknown key, a duplicate signal, a non-digest
reference or an oversize document is refused with a named error, never
dropped. A misspelt key that was silently ignored would classify every signal
``unknown`` and look like a real result.

:func:`verify_insurability` re-derives a stored record from the map bytes and
answers ``verified=True`` only when everything it was asked to check was
checked and held (decision A23: a verifier never answers True for what it did
not check — a record that classifies nothing verifies nothing).

This module records no coverage decision, no insurability verdict, no premium
and no payout; the output keys pass
:func:`~novafabric.risk_transfer._guard.reject_determination_fields`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from novafabric._decode_error import without_document
from novafabric.risk_transfer._guard import (
    InvalidReferenceError,
    UnboundedFieldError,
    check_label,
    validate_ref,
    validate_refs,
)
from novafabric.risk_transfer.actuarial import LossFeature

INSURABILITY_SCHEMA_VERSION = "0.1.0"

#: Most entries a declared coverage map may carry.
MAX_MAP_ENTRIES = 256
#: Most recorded signals one record may classify.
MAX_SIGNALS = 256
#: Most evidence digests one signal may cite.
MAX_EVIDENCE_REFS = 64
#: Largest coverage-map document accepted, in bytes.
MAX_MAP_BYTES = 1 * 1024 * 1024

#: A class a coverage map's author may declare for a signal.
DeclaredClass = Literal["affirmative", "silent", "excluded"]
#: A class a record may carry: a declared class, or ``unknown`` (not in the map).
InsurabilityClass = Literal["affirmative", "silent", "excluded", "unknown"]
#: The class of a signal the declared map does not name.
UNMAPPED_CLASS: Literal["unknown"] = "unknown"

_MAP_LABEL_PATTERN = r"[A-Za-z0-9][A-Za-z0-9 ._:()/-]{0,127}"

#: Machine-readable reasons :func:`verify_insurability` can report.
VerificationFailureCode = Literal[
    "record_invalid",
    "map_ref_mismatch",
    "map_invalid",
    "classification_mismatch",
    "nothing_to_verify",
]


class InvalidInsurabilityInputError(Exception):
    """A coverage map or signal list that cannot be classified unambiguously.

    Raised for a duplicate signal, a map entry declaring ``unknown``, a
    document that is not JSON or has the wrong shape. Deliberately **not** a
    ``ValueError``: pydantic folds a ``ValueError`` raised in a validator into
    a generic ``ValidationError`` and the caller loses the named reason.
    """


class InconsistentClassificationError(Exception):
    """A classification whose references contradict its own class.

    ``unknown`` means the declared map does not name the signal, so it cannot
    cite a map entry or a clause; any other class came from a map entry, so it
    must cite one. A record that breaks either rule was not produced by
    :func:`classify_signals` and is refused rather than displayed.
    """


def _sha256(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _signal_label(value: str) -> str:
    return check_label(value, what="signal")


# ── Inputs: the declared coverage map and the recorded signals ────────────


class CoverageMapEntry(BaseModel):
    """One declared mapping: ``signal`` → the class its author declared."""

    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)

    signal: str
    declared_class: DeclaredClass = Field(alias="class")
    #: Digest of the policy wording this mapping rests on, when declared.
    clause_ref: str | None = None

    @field_validator("signal")
    @classmethod
    def _check_signal(cls, value: str) -> str:
        return _signal_label(value)

    @field_validator("declared_class", mode="before")
    @classmethod
    def _refuse_unknown(cls, value: Any) -> Any:
        if value == UNMAPPED_CLASS:
            raise InvalidInsurabilityInputError(
                "a coverage map may not declare class 'unknown'; it is reserved for a "
                "signal the map does not name (declare affirmative, silent or excluded)"
            )
        return value

    @field_validator("clause_ref")
    @classmethod
    def _check_clause(cls, value: str | None) -> str | None:
        return validate_ref(value)

    def canonical_bytes(self) -> bytes:
        """Return this entry as canonical JSON (sorted keys, no spaces, ASCII).

        ``basis_ref`` is the ``sha256`` of these bytes, so a consumer holding
        the map can recompute it without NovaFabric.
        """
        body: dict[str, str] = {"signal": self.signal, "class": self.declared_class}
        if self.clause_ref is not None:
            body["clause_ref"] = self.clause_ref
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")

    @property
    def entry_ref(self) -> str:
        """``sha256:`` digest of :meth:`canonical_bytes`."""
        return _sha256(self.canonical_bytes())


class CoverageMap(BaseModel):
    """A declared coverage map: which signals a policy grants, is silent on, or excludes."""

    model_config = ConfigDict(extra="forbid")

    #: Optional human label for the map (e.g. a policy form and edition).
    label: str | None = None
    entries: list[CoverageMapEntry] = Field(min_length=1)

    @field_validator("label")
    @classmethod
    def _check_label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return check_label(value, what="label", pattern=_MAP_LABEL_PATTERN)

    @field_validator("entries", mode="before")
    @classmethod
    def _cap_entries(cls, value: Any) -> Any:
        if isinstance(value, list) and len(value) > MAX_MAP_ENTRIES:
            raise UnboundedFieldError(
                f"coverage map has {len(value)} entries (cap {MAX_MAP_ENTRIES})"
            )
        return value

    @model_validator(mode="after")
    def _unique_signals(self) -> CoverageMap:
        seen: set[str] = set()
        for entry in self.entries:
            if entry.signal in seen:
                raise InvalidInsurabilityInputError(
                    f"coverage map declares signal {entry.signal!r} more than once; "
                    "one signal must map to exactly one class"
                )
            seen.add(entry.signal)
        return self

    def lookup(self) -> dict[str, CoverageMapEntry]:
        """Return the entries keyed by signal."""
        return {entry.signal: entry for entry in self.entries}


class RecordedSignal(BaseModel):
    """A risk signal recorded for a run, with the digests that evidence it."""

    model_config = ConfigDict(extra="forbid")

    signal: str
    evidence_refs: list[str] = Field(default_factory=list)

    @field_validator("signal")
    @classmethod
    def _check_signal(cls, value: str) -> str:
        return _signal_label(value)

    @field_validator("evidence_refs")
    @classmethod
    def _check_evidence(cls, value: list[str]) -> list[str]:
        return validate_refs(value, limit=MAX_EVIDENCE_REFS)


# ── Output: the classification record ─────────────────────────────────────


class SignalClassification(BaseModel):
    """One recorded signal and the class the declared map gives it (or ``unknown``)."""

    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)

    signal: str
    coverage_class: InsurabilityClass = Field(alias="class")
    #: Digest of the canonical map entry that produced the class; ``None`` for ``unknown``.
    basis_ref: str | None = None
    #: The entry's declared clause digest, carried through; ``None`` when not declared.
    clause_ref: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)

    @field_validator("signal")
    @classmethod
    def _check_signal(cls, value: str) -> str:
        return _signal_label(value)

    @field_validator("basis_ref", "clause_ref")
    @classmethod
    def _check_refs(cls, value: str | None) -> str | None:
        return validate_ref(value)

    @field_validator("evidence_refs")
    @classmethod
    def _check_evidence(cls, value: list[str]) -> list[str]:
        return validate_refs(value, limit=MAX_EVIDENCE_REFS)

    @model_validator(mode="after")
    def _check_consistency(self) -> SignalClassification:
        if self.coverage_class == UNMAPPED_CLASS:
            if self.basis_ref is not None or self.clause_ref is not None:
                raise InconsistentClassificationError(
                    f"signal {self.signal!r} is 'unknown' (not in the declared map) but "
                    "cites a map entry or clause"
                )
        elif self.basis_ref is None:
            raise InconsistentClassificationError(
                f"signal {self.signal!r} is {self.coverage_class!r} but cites no basis_ref; "
                "a declared class must name the map entry it came from"
            )
        return self


class Insurability(BaseModel):
    """``risk_transfer.insurability`` — per-signal classification evidence (NF-390).

    Records which class a *declared* coverage map gives each recorded signal.
    Not an insurability determination, a coverage decision or a rating.
    """

    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)

    schema_version: str = INSURABILITY_SCHEMA_VERSION
    #: ``sha256`` of the exact coverage-map bytes that were classified against.
    coverage_map_ref: str
    classifications: list[SignalClassification] = Field(default_factory=list)

    @field_validator("coverage_map_ref")
    @classmethod
    def _check_map_ref(cls, value: str) -> str:
        validate_ref(value)
        return value

    @field_validator("classifications", mode="before")
    @classmethod
    def _cap_classifications(cls, value: Any) -> Any:
        if isinstance(value, list) and len(value) > MAX_SIGNALS:
            raise UnboundedFieldError(f"{len(value)} classifications (cap {MAX_SIGNALS})")
        return value

    @model_validator(mode="after")
    def _unique_signals(self) -> Insurability:
        seen: set[str] = set()
        for item in self.classifications:
            if item.signal in seen:
                raise InconsistentClassificationError(
                    f"signal {item.signal!r} is classified more than once"
                )
            seen.add(item.signal)
        return self

    def class_counts(self) -> dict[str, int]:
        """Return how many signals carry each class (all four keys, zeros included)."""
        counts = {"affirmative": 0, "silent": 0, "excluded": 0, UNMAPPED_CLASS: 0}
        for item in self.classifications:
            counts[item.coverage_class] += 1
        return counts


# ── Parsing ───────────────────────────────────────────────────────────────


def _load_json(raw: bytes, what: str) -> Any:
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise InvalidInsurabilityInputError(
            f"{what} is not valid JSON: {exc}"
        ) from without_document(exc)
    except RecursionError as exc:
        raise InvalidInsurabilityInputError(f"{what} is nested too deeply to read") from exc


def parse_coverage_map(document: Any) -> CoverageMap:
    """Validate a parsed coverage-map document (``{label?, entries: [...]}``).

    Raises:
        InvalidInsurabilityInputError: not an object, duplicate signal, or a
            declared ``unknown``.
        pydantic.ValidationError: unknown key, missing field, empty map.
        InvalidReferenceError, UnboundedFieldError: bad digest, too many entries.
    """
    if not isinstance(document, Mapping):
        raise InvalidInsurabilityInputError(
            "coverage map must be a JSON object: {label?, entries: [{signal, class, clause_ref?}]}"
        )
    return CoverageMap.model_validate(dict(document))


def parse_signals(document: Any) -> list[RecordedSignal]:
    """Validate a declared signal list (a list, or ``{signals: [...]}``).

    Duplicate signal names are refused: two entries for one signal would make
    the record's evidence for it ambiguous.

    Raises:
        InvalidInsurabilityInputError: wrong shape or a duplicate signal.
        pydantic.ValidationError: unknown key or missing field in an entry.
        InvalidReferenceError, UnboundedFieldError: bad digest, too many signals.
    """
    entries = document
    if isinstance(document, Mapping):
        unknown = sorted(str(key) for key in document if key != "signals")
        if unknown:
            raise InvalidInsurabilityInputError(
                f"signals document has unknown key(s) {unknown}; allowed: signals"
            )
        entries = document.get("signals")
    if not isinstance(entries, list):
        raise InvalidInsurabilityInputError(
            "signals must be a JSON list (or {signals: [...]}) of {signal, evidence_refs?}"
        )
    if len(entries) > MAX_SIGNALS:
        raise UnboundedFieldError(f"{len(entries)} signals (cap {MAX_SIGNALS})")
    signals = [RecordedSignal.model_validate(entry) for entry in entries]
    seen: set[str] = set()
    for item in signals:
        if item.signal in seen:
            raise InvalidInsurabilityInputError(
                f"signal {item.signal!r} is listed more than once; list each signal once "
                "with all of its evidence_refs"
            )
        seen.add(item.signal)
    return signals


def signals_from_loss_features(features: Iterable[LossFeature]) -> list[RecordedSignal]:
    """Turn recorded NF-381 loss features into risk signals.

    A feature is a signal when it records an occurrence: a ``count`` above
    zero, or a ``value_digest`` with no count. A recorded zero (``count=0``)
    says the surface was present and nothing happened, so it is not a signal.
    The same feature recorded for several windows is one signal citing every
    digest, in first-seen order.

    Raises:
        ValueError: a feature name that is not a lower-case machine label.
        UnboundedFieldError: more than :data:`MAX_SIGNALS` distinct signals.
    """
    order: list[str] = []
    refs: dict[str, list[str]] = {}
    for feature in features:
        occurred = (feature.count is not None and feature.count > 0) or (
            feature.count is None and feature.value_digest is not None
        )
        if not occurred:
            continue
        name = _signal_label(feature.feature)
        if name not in refs:
            order.append(name)
            refs[name] = []
        digest = feature.value_digest
        if digest is not None and digest not in refs[name]:
            refs[name].append(digest)
    if len(order) > MAX_SIGNALS:
        raise UnboundedFieldError(f"{len(order)} signals (cap {MAX_SIGNALS})")
    return [RecordedSignal(signal=name, evidence_refs=refs[name]) for name in order]


# ── Classification ────────────────────────────────────────────────────────


def classify_signals(
    coverage_map: CoverageMap, signals: Iterable[RecordedSignal]
) -> list[SignalClassification]:
    """Give each signal the class the declared map names for it, else ``unknown``.

    Pure and deterministic: output follows the order of ``signals``. Copies
    the declared class; infers nothing.
    """
    table = coverage_map.lookup()
    out: list[SignalClassification] = []
    for item in signals:
        entry = table.get(item.signal)
        body: dict[str, Any] = {"signal": item.signal, "evidence_refs": list(item.evidence_refs)}
        if entry is None:
            body["class"] = UNMAPPED_CLASS
        else:
            body["class"] = entry.declared_class
            body["basis_ref"] = entry.entry_ref
            body["clause_ref"] = entry.clause_ref
        out.append(SignalClassification.model_validate(body))
    return out


def _as_signal(value: RecordedSignal | Mapping[str, Any]) -> RecordedSignal:
    return value if isinstance(value, RecordedSignal) else RecordedSignal.model_validate(value)


def build_insurability(
    *,
    coverage_map: bytes,
    signals: Iterable[RecordedSignal | Mapping[str, Any]] = (),
) -> Insurability:
    """Classify recorded signals against a declared coverage map (NF-390).

    ``coverage_map`` is the raw map document; its ``sha256`` becomes
    ``coverage_map_ref``, so the reference always names exactly the bytes
    that were classified against. An empty ``signals`` yields a record with
    no classifications — *no signal recorded*, not *no risk*.

    Raises:
        InvalidInsurabilityInputError, UnboundedFieldError,
        InvalidReferenceError, pydantic.ValidationError: on bad input.
    """
    if len(coverage_map) > MAX_MAP_BYTES:
        raise UnboundedFieldError(
            f"coverage map is {len(coverage_map)} bytes (cap {MAX_MAP_BYTES})"
        )
    parsed = parse_coverage_map(_load_json(coverage_map, "coverage map"))
    recorded = [_as_signal(s) for s in signals]
    if len(recorded) > MAX_SIGNALS:
        raise UnboundedFieldError(f"{len(recorded)} signals (cap {MAX_SIGNALS})")
    seen: set[str] = set()
    for item in recorded:
        if item.signal in seen:
            raise InvalidInsurabilityInputError(f"signal {item.signal!r} is listed more than once")
        seen.add(item.signal)
    return Insurability(
        coverage_map_ref=_sha256(coverage_map),
        classifications=classify_signals(parsed, recorded),
    )


# ── Verification ──────────────────────────────────────────────────────────


class VerificationFailure(BaseModel):
    """One reason a record did not verify."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: VerificationFailureCode
    detail: str


class InsurabilityVerification(BaseModel):
    """Result of :func:`verify_insurability`.

    ``verified`` is ``True`` only when the map binding was checked, the map
    parsed, at least one classification existed, and every classification
    re-derived from the map — and nothing failed.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    verified: bool
    failures: list[VerificationFailure] = Field(default_factory=list)


_RECORD_ERRORS: tuple[type[BaseException], ...] = (
    ValidationError,
    ValueError,
    TypeError,
    InvalidInsurabilityInputError,
    InconsistentClassificationError,
    InvalidReferenceError,
    UnboundedFieldError,
)


def _failed(code: VerificationFailureCode, detail: str) -> InsurabilityVerification:
    return InsurabilityVerification(
        verified=False, failures=[VerificationFailure(code=code, detail=detail)]
    )


def verify_insurability(
    record: Insurability | Mapping[str, Any], coverage_map: bytes
) -> InsurabilityVerification:
    """Re-derive ``record`` from the declared map and report whether it holds.

    Fail-closed and total: never raises on a bad record or map, and answers
    ``verified=True`` only for what it actually checked (decision A23). In
    order: the record validates; ``coverage_map_ref`` is the ``sha256`` of
    ``coverage_map``; the map parses; the record classifies at least one
    signal (a record that classifies nothing has nothing to verify); and each
    classification equals the one :func:`classify_signals` derives from the
    map for the same signal and evidence.
    """
    if isinstance(record, Insurability):
        parsed_record = record
    else:
        try:
            parsed_record = Insurability.model_validate(dict(record))
        except _RECORD_ERRORS as exc:
            return _failed("record_invalid", f"record does not validate ({type(exc).__name__})")

    if not isinstance(coverage_map, (bytes, bytearray)) or len(coverage_map) > MAX_MAP_BYTES:
        return _failed("map_invalid", "coverage map must be bytes no larger than the cap")
    actual_ref = _sha256(bytes(coverage_map))
    if actual_ref != parsed_record.coverage_map_ref:
        return _failed(
            "map_ref_mismatch",
            f"coverage_map_ref {parsed_record.coverage_map_ref} does not match the supplied "
            f"map ({actual_ref})",
        )
    try:
        parsed_map = parse_coverage_map(_load_json(bytes(coverage_map), "coverage map"))
    except _RECORD_ERRORS as exc:
        return _failed("map_invalid", f"coverage map does not validate ({type(exc).__name__})")

    if not parsed_record.classifications:
        return _failed(
            "nothing_to_verify",
            "record classifies no signal; an empty record is not verified evidence",
        )

    signals = [
        RecordedSignal(signal=item.signal, evidence_refs=list(item.evidence_refs))
        for item in parsed_record.classifications
    ]
    derived = classify_signals(parsed_map, signals)
    failures: list[VerificationFailure] = []
    for index, (stored, expected) in enumerate(
        zip(parsed_record.classifications, derived, strict=True)
    ):
        if stored.model_dump(mode="json", by_alias=True) != expected.model_dump(
            mode="json", by_alias=True
        ):
            failures.append(
                VerificationFailure(
                    code="classification_mismatch",
                    detail=(
                        f"classifications[{index}] signal {stored.signal!r}: recorded class "
                        f"{stored.coverage_class!r}, the declared map gives "
                        f"{expected.coverage_class!r} (or a different basis/clause)"
                    ),
                )
            )
    return InsurabilityVerification(verified=not failures, failures=failures)


__all__ = [
    "INSURABILITY_SCHEMA_VERSION",
    "MAX_EVIDENCE_REFS",
    "MAX_MAP_BYTES",
    "MAX_MAP_ENTRIES",
    "MAX_SIGNALS",
    "UNMAPPED_CLASS",
    "CoverageMap",
    "CoverageMapEntry",
    "DeclaredClass",
    "InconsistentClassificationError",
    "Insurability",
    "InsurabilityClass",
    "InsurabilityVerification",
    "InvalidInsurabilityInputError",
    "RecordedSignal",
    "SignalClassification",
    "VerificationFailure",
    "VerificationFailureCode",
    "build_insurability",
    "classify_signals",
    "parse_coverage_map",
    "parse_signals",
    "signals_from_loss_features",
    "verify_insurability",
]
