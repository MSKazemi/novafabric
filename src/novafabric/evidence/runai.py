"""Derived evidence from exported Run:ai workload and audit records (experimental).

Takes two JSON files an authorized operator already saved from a Run:ai control
plane (a workload list and an audit log), and produces a DSSE-signed in-toto
statement about **one** workload. Nothing calls Run:ai and nothing is sent.

What the statement does and does not mean:

* The exports are unsigned. The signature is the *ingester's*, made after
  collection.
* An audit record is linked only when its entity type is the one the operator
  declared, its entity ID equals the workload ID, and its tenant and cluster
  match the workload's. Nothing is joined by name, time or order.
* Only allow-listed metadata is copied. Commands, arguments, environment
  variables, images, URLs, source addresses and free-form metadata never enter
  the statement.
* Actors, actions and phases are what the source claims, not observed effects.

The accepted field names follow the public 3.0 REST API reference. They have not
been checked against a live Run:ai installation.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from novafabric._json_depth import loads_bounded
from novafabric.evidence.intoto import (
    DSSE_PAYLOAD_TYPE,
    INTOTO_STATEMENT_TYPE,
    dsse_sign,
    dsse_verify,
    make_intoto_statement,
)

# The bounded file reader, digest and string rules are shared with the Kubernetes
# audit importer so the two refuse the same inputs.
from novafabric.evidence.k8s_audit import (
    K8sAuditSourceError,
    SourceDigest,
    Status,
    Verification,
    _digest,
    _read_source,
    _Strict,
    _text,
)
from novafabric.evidence.signing import verify_with_pem

PREDICATE_TYPE = "https://novafabric.ai/runai-offline-derivation/v0"
SUBJECT_NAME = "runai-workload-export"

SUPPORTED_SOURCE_VERSIONS = ("3.0",)
MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_RECORDS = 50_000

CAVEATS = (
    "source exports are unsigned; the signature is the ingester's, made after collection",
    "actors, actions, results and phases are source claims, not observed effects",
    "the source version and the audit entity type are stated by the operator",
    "records removed or edited before ingest cannot be detected",
    "timestamps are the source's clocks; no event ordering is asserted",
)


class RunAISourceError(ValueError):
    """A source file is unreadable, too large or not the expected export shape."""


class WorkloadRecord(_Strict):
    """Allow-listed metadata of one workload. ``None`` means the source had none."""

    workload_id: str
    tenant_id: int
    cluster_id: str
    project_id: str
    phase: str
    name: str | None = None
    workload_type: str | None = None
    namespace: str | None = None
    k8s_phase: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    phase_updated_at: str | None = None
    completed_at: str | None = None
    deleted_at: str | None = None


class AuditEntry(_Strict):
    """Allow-listed metadata of one audit record."""

    tenant_id: str
    subject: str
    action: str
    result: str
    audit_id: str | None = None
    timestamp: str | None = None
    subject_type: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None
    entity_name: str | None = None
    cluster_id: str | None = None
    http_status_code: int | None = None
    request_id: str | None = None


class Scope(_Strict):
    """What the operator stated, independently of the export contents."""

    source_version: str
    cluster_id: str
    project_id: str
    workload_id: str
    audit_entity_type: str


class Coverage(_Strict):
    workload_rows: int = 0
    workload_invalid: int = 0
    workload_duplicate: int = 0
    workload_conflicting: int = 0
    workload_other_id: int = 0
    workload_out_of_scope: int = 0
    audit_rows: int = 0
    audit_linked: int = 0
    audit_invalid: int = 0
    audit_duplicate: int = 0
    audit_conflicting: int = 0
    audit_other_entity: int = 0
    audit_scope_unresolved: int = 0
    audit_name_only: int = 0
    audit_partial_export: bool = False


class Derivation(_Strict):
    """The in-toto predicate."""

    schema_version: Literal["0.1.0"] = "0.1.0"
    scope: Scope
    collected_at: str | None
    derived_at: str
    workload_source: SourceDigest
    audit_source: SourceDigest
    producer_signature: Literal["none"] = "none"
    signed_by: Literal["ingester_after_collection"] = "ingester_after_collection"
    coverage: Coverage
    status: Status
    reasons: list[str]
    caveats: list[str]
    workload: WorkloadRecord | None
    audit_records: list[AuditEntry]


def _read(path: Path) -> bytes:
    try:
        return _read_source(path, MAX_SOURCE_BYTES)
    except K8sAuditSourceError as exc:
        raise RunAISourceError(str(exc)) from exc


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("repeated JSON key")
    return result


def _rows(data: bytes, key: str) -> tuple[list[Any], dict[str, Any]]:
    try:
        text = data.decode("utf-8")
        # A repeated key would let the file read one way here and another elsewhere.
        json.loads(text, object_pairs_hook=_unique_keys)
        document = loads_bounded(text)
    except (ValueError, RecursionError) as exc:
        raise RunAISourceError(f"{key} export is not acceptable JSON") from exc
    if not isinstance(document, dict) or not isinstance(document.get(key), list):
        raise RunAISourceError(f"export must be a JSON object with a {key!r} array")
    rows: list[Any] = document[key]
    if len(rows) > MAX_RECORDS:
        raise RunAISourceError(f"{key} export has more than {MAX_RECORDS} records")
    return rows, document


def _required(value: Any) -> str:
    text = _text(value)
    if text is None:
        raise ValueError("required field is missing")
    return text


def _integer(value: Any) -> int | None:
    if value is not None and type(value) is not int:
        raise ValueError("not an integer")
    return value


def _workload(row: Any) -> WorkloadRecord:
    if not isinstance(row, dict):
        raise ValueError("not an object")
    tenant = _integer(row.get("tenantId"))
    if tenant is None:
        raise ValueError("required field is missing")
    return WorkloadRecord(
        workload_id=_required(row.get("id")),
        tenant_id=tenant,
        cluster_id=_required(row.get("clusterId")),
        project_id=_required(row.get("projectId")),
        phase=_required(row.get("phase")),
        name=_text(row.get("name")),
        workload_type=_text(row.get("type")),
        namespace=_text(row.get("namespace")),
        k8s_phase=_text(row.get("k8sPhase")),
        created_at=_text(row.get("createdAt")),
        updated_at=_text(row.get("updatedAt")),
        phase_updated_at=_text(row.get("phaseUpdatedAt")),
        completed_at=_text(row.get("completedAt")),
        deleted_at=_text(row.get("deletedAt")),
    )


def _audit_entry(row: Any) -> AuditEntry:
    if not isinstance(row, dict):
        raise ValueError("not an object")
    return AuditEntry(
        tenant_id=_required(row.get("tenant_id")),
        subject=_required(row.get("subject")),
        action=_required(row.get("action")),
        result=_required(row.get("result")),
        audit_id=_text(row.get("id")),
        timestamp=_text(row.get("timestamp")),
        subject_type=_text(row.get("subject_type")),
        entity_type=_text(row.get("entity_type")),
        entity_id=_text(row.get("entity_id")),
        entity_name=_text(row.get("entity_name")),
        cluster_id=_text(row.get("cluster_id")),
        http_status_code=_integer(row.get("http_status_code")),
        request_id=_text(row.get("request_id")),
    )


def _select_workload(
    rows: list[Any], scope: Scope, counts: dict[str, int]
) -> WorkloadRecord | None:
    found: list[WorkloadRecord] = []
    for row in rows:
        counts["workload_rows"] += 1
        try:
            record = _workload(row)
        except ValueError:
            counts["workload_invalid"] += 1
            continue
        if record.workload_id != scope.workload_id:
            counts["workload_other_id"] += 1
        elif (record.cluster_id, record.project_id) != (scope.cluster_id, scope.project_id):
            counts["workload_out_of_scope"] += 1
        elif record in found:
            counts["workload_duplicate"] += 1
        else:
            found.append(record)
    if len(found) > 1:
        # Two different states for one ID: choosing one would be a guess.
        counts["workload_conflicting"] = len(found)
        return None
    return found[0] if found else None


def _link_audit(
    rows: list[Any], scope: Scope, workload: WorkloadRecord | None, counts: dict[str, int]
) -> list[AuditEntry]:
    entries: list[AuditEntry] = []
    seen: set[AuditEntry] = set()
    by_id: dict[str, int] = {}
    for row in rows:
        counts["audit_rows"] += 1
        try:
            entry = _audit_entry(row)
        except ValueError:
            counts["audit_invalid"] += 1
            continue
        if entry in seen:
            counts["audit_duplicate"] += 1
            continue
        seen.add(entry)
        entries.append(entry)
        if entry.audit_id is not None:
            by_id[entry.audit_id] = by_id.get(entry.audit_id, 0) + 1

    linked: list[AuditEntry] = []
    for entry in entries:
        if entry.audit_id is not None and by_id[entry.audit_id] > 1:
            counts["audit_conflicting"] += 1
        elif entry.entity_type != scope.audit_entity_type:
            counts["audit_other_entity"] += 1
        elif (
            entry.entity_id is None
            and entry.entity_name is not None
            and workload is not None
            and entry.entity_name == workload.name
        ):
            counts["audit_name_only"] += 1
        elif entry.entity_id != scope.workload_id:
            counts["audit_other_entity"] += 1
        elif workload is None or (entry.tenant_id, entry.cluster_id) != (
            str(workload.tenant_id),
            workload.cluster_id,
        ):
            counts["audit_scope_unresolved"] += 1
        else:
            linked.append(entry)
    counts["audit_linked"] = len(linked)
    return sorted(linked, key=lambda e: e.model_dump_json())


def _build(
    workloads: bytes,
    audit: bytes,
    *,
    scope: Scope,
    collected_at: str | None,
    derived_at: str,
) -> Derivation:
    if scope.source_version not in SUPPORTED_SOURCE_VERSIONS:
        raise RunAISourceError(
            f"unsupported source version; supported: {', '.join(SUPPORTED_SOURCE_VERSIONS)}"
        )
    counts = {name: 0 for name in Coverage.model_fields if name != "audit_partial_export"}
    workload_rows, _ = _rows(workloads, "workloads")
    audit_rows, audit_document = _rows(audit, "audit_logs")
    workload = _select_workload(workload_rows, scope, counts)
    records = _link_audit(audit_rows, scope, workload, counts)
    total = audit_document.get("total")
    partial = type(total) is int and total > len(audit_rows)
    coverage = Coverage(**counts, audit_partial_export=partial)

    invalid = [
        name for name in ("workload_conflicting", "audit_conflicting") if getattr(coverage, name)
    ]
    gaps = [
        name
        for name in (
            "workload_invalid",
            "workload_duplicate",
            "audit_invalid",
            "audit_duplicate",
            "audit_scope_unresolved",
            "audit_name_only",
            "audit_partial_export",
        )
        if getattr(coverage, name)
    ]
    if workload is None and not coverage.workload_conflicting:
        gaps.append("workload_not_found")
    if not records:
        gaps.append("no_audit_records_linked")
    status: Status = "INVALID" if invalid else "UNKNOWN" if gaps else "PASS"
    return Derivation(
        scope=scope,
        collected_at=collected_at,
        derived_at=derived_at,
        workload_source=_digest(workloads),
        audit_source=_digest(audit),
        coverage=coverage,
        status=status,
        reasons=invalid + gaps,
        caveats=list(CAVEATS),
        workload=workload,
        audit_records=records,
    )


def derive_runai_evidence(
    workload_export: Path,
    audit_export: Path,
    *,
    source_version: str,
    cluster_id: str,
    project_id: str,
    workload_id: str,
    audit_entity_type: str,
    signer: Any,
    collected_at: str | None = None,
) -> dict[str, Any]:
    """Return a signed DSSE envelope about one workload. The sources are only read.

    Raises :class:`RunAISourceError`.
    """
    stated = (cluster_id, project_id, workload_id, audit_entity_type)
    if not all(stated):
        raise RunAISourceError("cluster, project, workload and entity type must be non-empty")
    derivation = _build(
        _read(workload_export),
        _read(audit_export),
        scope=Scope(
            source_version=source_version,
            cluster_id=cluster_id,
            project_id=project_id,
            workload_id=workload_id,
            audit_entity_type=audit_entity_type,
        ),
        collected_at=collected_at,
        derived_at=datetime.now(timezone.utc).isoformat(),
    )
    statement = make_intoto_statement(
        PREDICATE_TYPE,
        SUBJECT_NAME,
        derivation.workload_source.sha256,
        derivation.model_dump(mode="json"),
    )
    return dsse_sign(statement, signer)


def _open_envelope(envelope: Any, public_pem: bytes) -> tuple[Derivation, str]:
    if envelope["payloadType"] != DSSE_PAYLOAD_TYPE or len(envelope["signatures"]) != 1:
        raise ValueError("unexpected envelope")
    base64.b64decode(envelope["payload"], validate=True)
    statement = dsse_verify(envelope, lambda pae, sig: verify_with_pem(public_pem, pae, sig))
    if statement["_type"] != INTOTO_STATEMENT_TYPE or statement["predicateType"] != PREDICATE_TYPE:
        raise ValueError("unexpected statement type")
    return (
        Derivation.model_validate(statement["predicate"]),
        str(statement["subject"][0]["digest"]["sha256"]),
    )


def verify_runai_evidence(
    envelope: dict[str, Any],
    *,
    trusted_public_key_pem: bytes | None,
    workload_export: Path | None = None,
    audit_export: Path | None = None,
) -> Verification:
    """Check a derived statement offline.

    ``PASS`` needs a pinned signer key, both sources present and unchanged, records
    that re-derive identically and a ``PASS`` recorded at derivation time. A bad
    signature or a mismatch is ``INVALID``; anything uncheckable is ``UNKNOWN``.
    """
    if trusted_public_key_pem is None:
        return Verification(status="UNKNOWN", reasons=["no_trusted_signer_key"])
    try:
        claimed, subject = _open_envelope(envelope, trusted_public_key_pem)
    except (KeyError, IndexError, TypeError, ValueError, ValidationError, RecursionError):
        return Verification(status="INVALID", reasons=["signature_or_statement_invalid"])
    if subject != claimed.workload_source.sha256:
        return Verification(status="INVALID", reasons=["subject_mismatch"])
    if workload_export is None or audit_export is None:
        return Verification(status="UNKNOWN", reasons=["source_not_supplied"])
    try:
        workloads, audit = _read(workload_export), _read(audit_export)
    except RunAISourceError:
        return Verification(status="UNKNOWN", reasons=["source_unreadable"])
    if (_digest(workloads), _digest(audit)) != (claimed.workload_source, claimed.audit_source):
        return Verification(status="INVALID", reasons=["source_digest_mismatch"])
    try:
        expected = _build(
            workloads,
            audit,
            scope=claimed.scope,
            collected_at=claimed.collected_at,
            derived_at=claimed.derived_at,
        )
    except RunAISourceError:
        return Verification(status="INVALID", reasons=["derivation_mismatch"])
    if expected != claimed:
        return Verification(status="INVALID", reasons=["derivation_mismatch"])
    return Verification(status=claimed.status, reasons=claimed.reasons)
