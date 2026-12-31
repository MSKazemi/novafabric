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
"""EU AI Act Article 12 automatic-logging conformance exporter (ADR-0107 NF-090).

Article 12(1) of Regulation (EU) 2024/1689 requires high-risk AI systems to
*technically allow for the automatic recording of events (logs) over the lifetime
of the system*. Art. 12(2) sets what logging is for: a level of traceability
appropriate to the intended purpose, through events relevant for (a) risk
situations and substantial modification, (b) post-market monitoring and (c)
monitoring the system's operation. Art. 12(3) adds minimum records for remote
biometric identification systems (Annex III point 1(a)). The report also covers
the log provisions outside Art. 12 that an assessment needs: the instructions for
use (Art. 13(3)(f)), log retention (Art. 19(1) for providers, Art. 26(6) for
deployers) and authority access (Art. 21(2)).

This is a **render-from-sealed-facts** exporter (same pattern as the Annex IV /
NIS2 exporters): it reads a run capsule's manifest, maps the evidence NovaFabric
already captured to each requirement, and marks it `complete` / `partial` /
`missing` — each with an ADR-0197 `evidence_source`, so a consumer can tell a
capsule-verified fact from an operator assertion.

Each row also has a ``basis`` (see :class:`Art12Requirement`): an AI Act duty; a
standards item that goes beyond the Act's text (log tamper-evidence — the Act does
not expressly require it); NovaFabric evidence that supports Act duties without
being one itself (input/output records); or not stated, when the row's provision
binds only remote biometric identification systems and none was declared (period
of use).

It renders evidence that **supports** an Art. 12 assessment; it does not certify
conformity (no verdict field). It runs offline against a local capsule — no server
mode, no network (ADR-0107 R-5).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from novafabric import _bounded_yaml
from novafabric._capsule_fs import is_capsule_regular_file, read_required_capsule_member
from novafabric.capture.streams import CAPSULE_STREAMS
from novafabric.compliance._retention import longest_span_days
from novafabric.compliance.audit.engine import _has_record, _records

from ._seal_guard import (
    CapsuleSealInvalidError,
    partial_if_capture_incomplete,
    report_view,
    seal_for_log_claims,
    unverifiable_before_file_digests,
)
from .models import (
    COMPLETENESS_COMPLETE,
    COMPLETENESS_MISSING,
    COMPLETENESS_PARTIAL,
    CompletenessSummaryEntry,
)
from .provenance import EvidenceSource, EvidenceSourceRef, build_capsule_ref, mark

#: Art. 19(1) / Art. 26(6) set a log-retention floor of "at least six months". A
#: declared number of days meets it for every record only when it covers the longest
#: six calendar months; below that it is reported as short of the floor.
LOG_RETENTION_FLOOR_DAYS: int = longest_span_days(6)

#: A free-text operator reference is shown in a row's reason on one line, at most
#: this many characters.
_REFERENCE_MAX_CHARS: int = 200

#: Every stream besides the trace whose records are events of the run: the streams
#: capture hooks, the capsule writer and ``record.*`` append to, and the two that
#: adapters name themselves. Left out on purpose: energy receipts and samples
#: (measurements of the job), ``lineage.jsonl`` (derived at finalize) and scores,
#: comments and attestations (notes made about a run).
_EVENT_STREAMS: tuple[str, ...] = (
    *sorted(CAPSULE_STREAMS - {"trace.jsonl"}),
    "a2a-tasks.jsonl",
    "agentcore-invocations.jsonl",
    "bedrock-traces.jsonl",
)

#: Said when all that shows the sender's events is the OTLP import's span count.
_COUNTED_NOT_KEPT = (
    " (only a count of the sender's agent spans: the import did not keep them)"
)

#: The spans NovaFabric writes about its own capture or import. Each wraps or groups
#: a run's records and is no event of the system, so alone it is no log. Spans that
#: producers and adapters write for agents, models and tools
#: (``novafabric.agent.*``, ``novafabric.adapter.*``) are events and do count.
_OWN_SPAN_NAMES: frozenset[str] = frozenset({
    "novafabric.capture",
    "novafabric.otlp_ingest",
    "novafabric.otlp_ingest.trace",
    "novafabric.otlp_ingest.shared_span_id",
    "novafabric.temporal_import",
    "novafabric.test_report_import",
})

ART12_STANDARD = (
    "EU AI Act Art. 12 — Record-keeping, with the related log provisions of "
    "Arts. 13(3)(f), 19(1), 21(2) and 26(6) (Regulation (EU) 2024/1689)"
)

#: Where a row's requirement comes from.
#: ``ai_act`` — a paragraph of Regulation (EU) 2024/1689.
#: ``standards`` — a logging-standard topic that goes beyond the Act's text.
#: ``novafabric_evidence`` — evidence NovaFabric records in support of Act duties,
#: not an Act duty itself.
#: ``not_stated`` — no basis is claimed: the provision the row cites binds only
#: systems this report was not told about.
RequirementBasis = Literal["ai_act", "standards", "novafabric_evidence", "not_stated"]

#: (requirement_key, human description) for the rows every report carries. Order
#: is stable for deterministic output; the first six keys are the original rows
#: and keep their positions.
ART12_REQUIREMENTS: tuple[tuple[str, str], ...] = (
    ("automatic_event_recording",
     "Art. 12(1) — the system technically allows the automatic recording of events "
     "(logs) over its lifetime"),
    ("period_of_use",
     "Art. 12(3)(a) — recording of the period of each use (start and end date and "
     "time); required for remote biometric identification systems (Annex III point "
     "1(a)), reported for every run"),
    ("traceability",
     "Art. 12(2), chapeau — logging ensures a level of traceability of the system's "
     "functioning appropriate to its intended purpose"),
    ("input_output_records",
     "NovaFabric evidence, not an Act duty of its own — recorded model inputs and "
     "outputs, supporting the Art. 12(2)(a)-(c) purposes (for remote biometric "
     "identification see also Art. 12(3)(c))"),
    ("tamper_evidence",
     "Standards item, beyond the Act's text — log integrity protection "
     "(prEN 18229-1; ISO/IEC 24970). The AI Act does not expressly require log "
     "tamper-protection"),
    ("retention",
     "Art. 19(1) (providers) / Art. 26(6) (deployers) — automatically generated logs "
     "under the party's control kept for a period appropriate to the intended "
     "purpose, at least six months unless Union or national law provides otherwise"),
    ("risk_situation_events",
     "Art. 12(2)(a) — logging enables recording of events relevant for identifying "
     "situations that may present a risk within the meaning of Art. 79(1) or lead "
     "to a substantial modification"),
    ("post_market_monitoring_events",
     "Art. 12(2)(b) — logging enables recording of events relevant for facilitating "
     "post-market monitoring (Art. 72)"),
    ("deployer_monitoring_events",
     "Art. 12(2)(c) — logging enables recording of events relevant for monitoring "
     "the system's operation (Art. 26(5))"),
    ("log_instructions_for_use",
     "Art. 13(3)(f) — the instructions for use describe, where relevant, the "
     "mechanisms that let deployers properly collect, store and interpret the logs"),
    ("authority_log_access",
     "Art. 21(2) — on a reasoned request, the provider gives the competent authority "
     "access to the automatically generated logs under its control"),
)

#: Rows that apply only to remote biometric identification systems (Annex III
#: point 1(a)). A report carries them only with ``remote_biometric_identification``.
ART12_RBI_REQUIREMENTS: tuple[tuple[str, str], ...] = (
    ("rbi_reference_database",
     "Art. 12(3)(b) — the reference database against which input data has been "
     "checked (remote biometric identification only)"),
    ("rbi_matched_input_data",
     "Art. 12(3)(c) — the input data for which the search has led to a match "
     "(remote biometric identification only)"),
    ("rbi_verifying_persons",
     "Art. 12(3)(d) — identification of the natural persons involved in verifying "
     "the results, as referred to in Art. 14(5) (remote biometric identification "
     "only)"),
)

#: The basis of each row that is not an AI Act duty. Apart from these and
#: ``_RBI_ONLY_DUTY_ROWS``, every row is ``ai_act``.
ART12_NON_ACT_BASIS: dict[str, RequirementBasis] = {
    "input_output_records": "novafabric_evidence",
    "tamper_evidence": "standards",
}

#: Rows every report carries whose provision binds only remote biometric
#: identification systems. Without that declaration the row is still evidence, but
#: calling it an AI Act duty would claim an obligation that may not apply.
_RBI_ONLY_DUTY_ROWS: frozenset[str] = frozenset({"period_of_use"})


def _requirement_basis(key: str, *, remote_biometric_identification: bool) -> RequirementBasis:
    if key in _RBI_ONLY_DUTY_ROWS and not remote_biometric_identification:
        return "not_stated"
    return ART12_NON_ACT_BASIS.get(key, "ai_act")


def art12_requirements(
    *, remote_biometric_identification: bool = False,
) -> tuple[tuple[str, str], ...]:
    """The (key, label) rows a report carries; RBI-only rows only when they apply."""
    if remote_biometric_identification:
        return ART12_REQUIREMENTS + ART12_RBI_REQUIREMENTS
    return ART12_REQUIREMENTS


class Art12Requirement(BaseModel):
    """What one report row checks, and where that requirement comes from."""

    field_name: str
    label: str
    basis: RequirementBasis


class Art12ConformanceReport(BaseModel):
    """An EU AI Act Art. 12 record-keeping conformance evidence report."""

    standard: str = Field(default=ART12_STANDARD)
    deployment_id: str
    generated_at: str
    completeness_summary: list[CompletenessSummaryEntry]
    requirements: list[Art12Requirement] = Field(
        default_factory=list,
        description=(
            "One entry per completeness_summary row: the provision it cites and "
            "whether that is an AI Act duty, a standards item, NovaFabric evidence "
            "or not stated."
        ),
    )
    remote_biometric_identification: bool = Field(
        default=False,
        description=(
            "Whether the operator declared an Annex III point 1(a) remote biometric "
            "identification system, which adds the Art. 12(3)(b)-(d) rows."
        ),
    )
    disclaimer: str = Field(
        default=(
            "Renders evidence that supports an Art. 12 record-keeping assessment; "
            "it does not certify conformity. A qualified human makes the determination."
        )
    )
    # Intentionally NO conforming/verdict field — renders facts, never certifies.


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _entry(
    field_name: str,
    reason: str,
    *,
    complete: bool,
    source: EvidenceSource,
    ref: Any = None,
    partial: bool = False,
) -> CompletenessSummaryEntry:
    if source is EvidenceSource.capsule_verified:
        src, marked_ref = mark(source, ref=ref)
    else:
        src, marked_ref = mark(source)
    if partial:
        status = COMPLETENESS_PARTIAL
    else:
        status = COMPLETENESS_COMPLETE if complete else COMPLETENESS_MISSING
    return CompletenessSummaryEntry(
        field_name=field_name,
        status=status,
        reason=reason,
        evidence_source=src,
        evidence_ref=marked_ref,
    )


def _is_timestamp(value: object) -> bool:
    """True for an ISO 8601 string, or a date/datetime YAML already parsed."""
    if isinstance(value, date):  # datetime is a date subclass
        return True
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _one_line(text: str, limit: int = _REFERENCE_MAX_CHARS) -> str:
    """Operator free text as one bounded line: control characters and line breaks
    become spaces, runs of whitespace collapse, and an overlong value is cut with an
    ellipsis."""
    cleaned = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def _is_own_span(record: dict[str, Any]) -> bool:
    name = record.get("name")  # untrusted: not necessarily a string
    return isinstance(name, str) and name in _OWN_SPAN_NAMES


def _counts_ingested_spans(record: dict[str, Any]) -> bool:
    """True for an OTLP import span that says the import took spans of the sender.

    The importer keeps no agent span, so for an export of agent spans alone this
    count is all that says the sender recorded anything.
    """
    attributes = record.get("attributes")
    count = attributes.get("spans_ingested") if isinstance(attributes, dict) else None
    return (
        record.get("name") == "novafabric.otlp_ingest"
        and isinstance(count, int)
        and count > 0
    )


def _cv_or_unv(present: bool, capsule_ref: Any) -> EvidenceSource:
    """capsule_verified when present with a re-performable ref, else unverifiable."""
    if present and capsule_ref is not None:
        return EvidenceSource.capsule_verified
    return EvidenceSource.unverifiable


def _purpose_entry(
    field_name: str,
    purpose: str,
    *,
    has_events: bool,
    capsule_ref: EvidenceSourceRef | None,
    not_read: str,
    basis_note: str,
) -> CompletenessSummaryEntry:
    """An Art. 12(2)(a)-(c) row: the events exist; their relevance is not checked."""
    if has_events and capsule_ref is not None:
        return _entry(
            field_name,
            f"capsule carries recorded events{basis_note} that can serve "
            f"{purpose}; which events are relevant is set by the provider's risk "
            "management and is not checked here",
            complete=False, partial=True,
            source=EvidenceSource.capsule_verified, ref=capsule_ref,
        )
    return _entry(
        field_name,
        f"no automatically-recorded events found to serve {purpose}{not_read}",
        complete=False, source=EvidenceSource.unverifiable,
    )


#: Said on a row whose file was added after sealing.
_ADDED_NOT_READ = "; a file added after sealing is not covered by the seal and was not read"


#: Rows read from the event-stream files; ``period_of_use`` comes from ``capsule.yaml``.
_ROWS_FROM_STREAM_FILES = frozenset({
    "automatic_event_recording",
    "traceability",
    "input_output_records",
    "risk_situation_events",
    "post_market_monitoring_events",
    "deployer_monitoring_events",
    "authority_log_access",
    "rbi_matched_input_data",
})


def build_art12_report(
    capsule_dir: Path,
    *,
    deployment_id: str,
    retention_days: int | None = None,
    log_instructions_ref: str | None = None,
    remote_biometric_identification: bool = False,
) -> Art12ConformanceReport:
    """Build an Art. 12 conformance report from a run capsule.

    Args:
        capsule_dir: path to the run capsule directory (must contain ``capsule.yaml``).
        deployment_id: operator-assigned identifier for the AI system deployment.
        retention_days: operator-declared log-retention period, if any. Art. 19(1)
            and Art. 26(6) set a floor of at least six months (unless other Union or
            national law provides otherwise): a value below
            :data:`LOG_RETENTION_FLOOR_DAYS` is reported ``partial``, naming the
            shortfall.
        log_instructions_ref: operator-declared reference (document, section, URL)
            to the instructions-for-use text that describes how deployers collect,
            store and interpret the logs (Art. 13(3)(f)). A blank value is no
            declaration; the text is shown on one line, cut at 200 characters.
        remote_biometric_identification: the system is a remote biometric
            identification system (Annex III point 1(a)); adds the
            Art. 12(3)(b)-(d) rows.

    Raises:
        FileNotFoundError: if ``capsule.yaml`` is absent.
        CapsuleRequiredFileError: ``capsule.yaml`` is present but unusable (a
            link, FIFO, directory). Never an Art.12 record with empty fields.
        CapsuleSealInvalidError: the capsule carries a ``.seal`` that fails
            verification (edited after sealing, or a damaged or substituted seal).
            Refused rather than rendered from bytes the seal contradicts. A capsule
            that was never sealed, or whose valid seal does not bind the evidence
            streams, is still reported, as not tamper-evident. A file added after
            sealing is not read, and a row it would have served says so.
    """
    capsule_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="compliance export"
    )
    if capsule_text is None:
        raise FileNotFoundError(f"capsule.yaml not found in {capsule_dir}")
    manifest: dict[str, Any] = _bounded_yaml.safe_load(capsule_text) or {}
    # Tri-state, not capsule_seal_verifies: a seal that exists but does not verify is
    # evidence of tampering, so no report is built from the edited bytes.
    seal_state = seal_for_log_claims(capsule_dir)

    # Read what the seal covers, as the other regulatory reports do.
    with report_view(capsule_dir) as (view, seal):
        if seal.broken:  # it stopped verifying since the check above
            raise CapsuleSealInvalidError(capsule_dir, seal.reason or "seal_failed")
        return _render_art12(
            capsule_dir,
            view,
            manifest,
            seal_state,
            deployment_id=deployment_id,
            retention_days=retention_days,
            log_instructions_ref=log_instructions_ref,
            remote_biometric_identification=remote_biometric_identification,
        )


def _render_art12(
    capsule_dir: Path,
    view: Path,
    manifest: dict[str, Any],
    seal_state: str,
    *,
    deployment_id: str,
    retention_days: int | None,
    log_instructions_ref: str | None,
    remote_biometric_identification: bool,
) -> Art12ConformanceReport:
    """The report rows: files are read from *view*, the capsule without added files."""
    generated_at = _now()
    capsule_ref = build_capsule_ref(view, generated_at)

    def _has_stream(*names: str) -> bool:
        # A regular file in the capsule, never through a link (novafabric._capsule_fs).
        return any(is_capsule_regular_file(view, n) for n in names)

    def _ref(key: str) -> str:
        ref = manifest.get(key)
        return ref if isinstance(ref, str) else ""

    def _recorded(*names: str) -> bool:
        # Capture creates its streams empty for every run, so a file is evidence
        # only when it holds a record, as for the audit engine.
        return any(n and _has_stream(n) and _has_record(view, n) for n in names)

    def _has_span(wanted: Callable[[dict[str, Any]], bool], *names: str) -> bool:
        return any(
            n and _has_stream(n) and any(wanted(r) for r in _records(view, n))
            for n in names
        )

    def _has_system_span(*names: str) -> bool:
        return _has_span(lambda r: not _is_own_span(r), *names)

    def _not_read(*names: str) -> str:
        """The note for a row one of whose files is in the capsule but not in *view*."""
        left_out = any(
            n and is_capsule_regular_file(capsule_dir, n) and not _has_stream(n)
            for n in names
        )
        return _ADDED_NOT_READ if left_out else ""

    events_not_read = _not_read(*_EVENT_STREAMS, "trace.jsonl")
    io_not_read = _not_read("model-calls.jsonl", _ref("model_calls_ref"))
    # An event stream makes NovaFabric's own span a trace, so it counts here too.
    trace_not_read = _not_read("trace.jsonl", _ref("trace_ref"), *_EVENT_STREAMS)
    # seal_for_log_claims asks only for the files a reference digests; a trace added
    # after sealing leaves the logs as unbound as any other added stream.
    if seal_state == "bound" and (events_not_read or io_not_read or trace_not_read):
        seal_state = "unbound"

    entries: list[CompletenessSummaryEntry] = []

    # NovaFabric's own span is the root that recorded events hang from; with no
    # event and no other span, the trace shows nothing the system did.
    has_records = _recorded(*_EVENT_STREAMS)
    traced = _recorded("trace.jsonl", _ref("trace_ref"))
    has_trace = _has_system_span("trace.jsonl", _ref("trace_ref")) or (
        traced
        and (has_records or _recorded(_ref("model_calls_ref"), _ref("tool_calls_ref")))
    )
    counted_only = (
        traced
        and not has_trace
        and _has_span(_counts_ingested_spans, "trace.jsonl", _ref("trace_ref"))
    )
    own_span_only = (
        "; NovaFabric's own capture or import span is not counted"
        if traced and not has_trace and not counted_only
        else ""
    )

    # Automatic event recording — the capsule's event streams are the record. The row
    # is about the system's lifetime; one run's capsule shows that events were
    # recorded in that run, so the row is at most partial.
    has_events = has_records or _has_system_span("trace.jsonl")
    basis_note = ""
    if not has_events and _has_span(_counts_ingested_spans, "trace.jsonl"):
        has_events, basis_note = True, _COUNTED_NOT_KEPT
    # The added-file note stays last, where the other reports put it.
    events_note = own_span_only + events_not_read
    if has_events and capsule_ref is not None:
        entries.append(_entry(
            "automatic_event_recording",
            f"capsule carries recorded events{basis_note} from this one run; "
            "one run does not show that the system records events over its lifetime",
            complete=False, partial=True,
            source=EvidenceSource.capsule_verified, ref=capsule_ref,
        ))
    else:
        entries.append(_entry(
            "automatic_event_recording",
            f"no automatically-recorded events found in the capsule{events_note}",
            complete=False, source=EvidenceSource.unverifiable,
        ))

    # Period of use — start/end timestamps from the manifest.
    has_period = all(_is_timestamp(manifest.get(k)) for k in ("created_at", "finished_at"))
    entries.append(_entry(
        "period_of_use",
        "capsule manifest records created_at and finished_at (start/end of use)"
        if has_period
        else "capsule manifest has no readable created_at/finished_at timestamps",
        complete=has_period,
        source=_cv_or_unv(has_period, capsule_ref),
        ref=capsule_ref,
    ))

    # Traceability — a trace stream / trace_ref.
    if has_trace:
        traceability = "capsule carries an execution trace enabling traceability"
    elif counted_only:
        traceability = (
            f"capsule shows that the sender recorded agents{_COUNTED_NOT_KEPT}, so the "
            f"run cannot be traced step by step{trace_not_read}"
        )
    else:
        traceability = (
            f"no execution trace found for traceability{own_span_only}{trace_not_read}"
        )
    entries.append(_entry(
        "traceability",
        traceability,
        complete=has_trace,
        partial=counted_only,
        source=_cv_or_unv(has_trace or counted_only, capsule_ref),
        ref=capsule_ref,
    ))

    # Input/output records — NovaFabric evidence, not a stand-alone Act duty.
    has_io = _recorded("model-calls.jsonl", _ref("model_calls_ref"))
    entries.append(_entry(
        "input_output_records",
        "capsule carries recorded model calls; their content is not checked here"
        if has_io else f"no input/output records found{io_not_read}",
        complete=has_io,
        source=_cv_or_unv(has_io, capsule_ref),
        ref=capsule_ref,
    ))

    # Tamper-evidence — a standards item; a NovaSeal seal that verifies and binds the
    # evidence streams (review compliance-privacy-12): this read file names NovaFabric
    # never writes, so a hand-made file counted and a genuine `.seal/` read as unsealed.
    sealed = seal_state == "bound"
    if sealed and capsule_ref is not None:
        entries.append(_entry(
            "tamper_evidence",
            "the capsule's NovaSeal seal verifies against its files; a change made without "
            "re-sealing fails that check (the signer is not anchored to a trust list by this "
            "check)",
            complete=True, source=EvidenceSource.capsule_verified, ref=capsule_ref,
        ))
    elif seal_state == "unbound":
        # The seal verifies, but it cannot tell an untouched stream from an edited or
        # injected one, so it establishes nothing about the logs. Not "no seal".
        entries.append(_entry(
            "tamper_evidence",
            "a NovaSeal seal verifies but does not bind the evidence streams (it signs the "
            "manifest only, or a stream was added after sealing); log tamper-evidence is "
            "not established",
            complete=False, source=EvidenceSource.unverifiable,
        ))
    else:
        entries.append(_entry(
            "tamper_evidence",
            "no NovaSeal seal that verifies; log tamper-evidence is not established",
            complete=False, source=EvidenceSource.unverifiable,
        ))

    # Retention — operator-declared policy (Art. 19(1) / Art. 26(6)).
    if retention_days is not None and retention_days < LOG_RETENTION_FLOOR_DAYS:
        entries.append(_entry(
            "retention",
            f"operator-declared log retention of {retention_days} days is below the "
            f"six months (up to {LOG_RETENTION_FLOOR_DAYS} days) that Art. 19(1) / "
            "Art. 26(6) set, unless other Union or national law provides otherwise",
            complete=False, partial=True, source=EvidenceSource.operator_asserted,
        ))
    elif retention_days is not None:
        entries.append(_entry(
            "retention",
            f"operator-declared log retention of {retention_days} days, at least the "
            "six months Art. 19(1) / Art. 26(6) set",
            complete=True, source=EvidenceSource.operator_asserted,
        ))
    else:
        entries.append(_entry(
            "retention",
            "no operator-declared log-retention period",
            complete=False, source=EvidenceSource.operator_asserted,
        ))

    # Art. 12(2)(a)-(c) — the purposes logging must serve.
    entries.append(_purpose_entry(
        "risk_situation_events",
        "identifying risk situations (Art. 79(1)) and substantial modifications",
        has_events=has_events, capsule_ref=capsule_ref, not_read=events_note,
        basis_note=basis_note,
    ))
    entries.append(_purpose_entry(
        "post_market_monitoring_events",
        "post-market monitoring (Art. 72)",
        has_events=has_events, capsule_ref=capsule_ref, not_read=events_note,
        basis_note=basis_note,
    ))
    entries.append(_purpose_entry(
        "deployer_monitoring_events",
        "monitoring the system's operation (Art. 26(5))",
        has_events=has_events, capsule_ref=capsule_ref, not_read=events_note,
        basis_note=basis_note,
    ))

    # Art. 13(3)(f) — the instructions for use; an operator document.
    instructions_ref = _one_line(log_instructions_ref or "")
    if instructions_ref:
        entries.append(_entry(
            "log_instructions_for_use",
            "operator-declared instructions-for-use description of log collection, "
            f"storage and interpretation: {instructions_ref}",
            complete=True, source=EvidenceSource.operator_asserted,
        ))
    else:
        entries.append(_entry(
            "log_instructions_for_use",
            "no operator-declared instructions-for-use description of how deployers "
            "collect, store and interpret the logs",
            complete=False, source=EvidenceSource.operator_asserted,
        ))

    # Art. 21(2) — the capsule is a log an authority can be given and check offline.
    if has_events and capsule_ref is not None:
        if sealed:
            check = (
                "its NovaSeal seal verifies, so the authority can check it offline with "
                "`nova verify`"
            )
        elif seal_state == "unbound":
            check = (
                "its NovaSeal seal verifies but does not bind the evidence streams, so "
                "`nova verify` cannot show the authority that the logs are unchanged"
            )
        else:
            check = (
                "it carries no seal that verifies, so the authority cannot check its "
                "integrity with `nova verify`"
            )
        entries.append(_entry(
            "authority_log_access",
            "the capsule is a self-contained log the provider can hand to a competent "
            f"authority{basis_note}; {check}. Giving access is the provider's act and is not "
            "recorded here",
            complete=False, partial=True,
            source=EvidenceSource.capsule_verified, ref=capsule_ref,
        ))
    else:
        entries.append(_entry(
            "authority_log_access",
            "no automatically-recorded events found that could be given to an "
            f"authority{events_note}",
            complete=False, source=EvidenceSource.unverifiable,
        ))

    # Art. 12(3)(b)-(d) — remote biometric identification systems only.
    if remote_biometric_identification:
        entries.append(_entry(
            "rbi_reference_database",
            "NovaFabric capture does not record which reference database input data "
            "was checked against; the system must log it",
            complete=False, source=EvidenceSource.unverifiable,
        ))
        if has_io and capsule_ref is not None:
            entries.append(_entry(
                "rbi_matched_input_data",
                "capsule carries recorded model calls, but does not mark which inputs led "
                "to a match",
                complete=False, partial=True,
                source=EvidenceSource.capsule_verified, ref=capsule_ref,
            ))
        else:
            entries.append(_entry(
                "rbi_matched_input_data",
                f"no input records found, and matches are not marked{io_not_read}",
                complete=False, source=EvidenceSource.unverifiable,
            ))
        entries.append(_entry(
            "rbi_verifying_persons",
            "NovaFabric capture does not record who verified a result (Art. 14(5)); "
            "the system must log it",
            complete=False, source=EvidenceSource.unverifiable,
        ))

    entries = unverifiable_before_file_digests(entries, capsule_dir, _ROWS_FROM_STREAM_FILES)
    entries = partial_if_capture_incomplete(entries, capsule_dir)

    requirements = [
        Art12Requirement(
            field_name=key,
            label=label,
            basis=_requirement_basis(
                key, remote_biometric_identification=remote_biometric_identification
            ),
        )
        for key, label in art12_requirements(
            remote_biometric_identification=remote_biometric_identification
        )
    ]

    return Art12ConformanceReport(
        deployment_id=deployment_id,
        generated_at=generated_at,
        completeness_summary=entries,
        requirements=requirements,
        remote_biometric_identification=remote_biometric_identification,
    )


__all__ = [
    "ART12_NON_ACT_BASIS",
    "ART12_RBI_REQUIREMENTS",
    "ART12_REQUIREMENTS",
    "ART12_STANDARD",
    "LOG_RETENTION_FLOOR_DAYS",
    "Art12ConformanceReport",
    "Art12Requirement",
    "RequirementBasis",
    "art12_requirements",
    "build_art12_report",
]
