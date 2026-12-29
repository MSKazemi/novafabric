"""Derived evidence from exported Run:ai workload and audit records (experimental).

Takes two JSON files an authorized operator already saved from a Run:ai control
plane (a workload list and an audit log), and produces a DSSE-signed in-toto
statement about **one** workload. Nothing calls Run:ai and nothing is sent.
Optionally the statement also names one Run Capsule, by the root that an Evidence
Bundle of that capsule signs.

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
* A capsule binding is the operator's statement that the workload and the capsule
  belong together. Neither the exports nor the capsule show that.

The accepted field names follow the public 3.0 REST API reference. They have not
been checked against a live Run:ai installation.
"""

from __future__ import annotations

import base64
import functools
import json
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ValidationError

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleLinkError,
    read_capsule_file,
    refuse_capsule_links,
)
from novafabric._decode_error import without_document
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
from novafabric.evidence.merkle import capsule_root
from novafabric.evidence.signing import verify_with_pem

PREDICATE_TYPE = "https://novafabric.ai/runai-offline-derivation/v0"
SUBJECT_NAME = "runai-workload-export"

SUPPORTED_SOURCE_VERSIONS = ("3.0",)
MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_RECORDS = 50_000
MAX_MANIFEST_BYTES = 4 * 1024 * 1024

CAVEATS = (
    "source exports are unsigned; the signature is the ingester's, made after collection",
    "actors, actions, results and phases are source claims, not observed effects",
    "the source version and the audit entity type are stated by the operator",
    "records removed or edited before ingest cannot be detected",
    "timestamps are the source's clocks; no event ordering is asserted",
)
#: Added to a statement that names a capsule.
BINDING_CAVEAT = (
    "the link between the workload and the capsule is the operator's statement; "
    "neither the exports nor the capsule establish it"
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
    #: Left out of the statement when false: an earlier verifier rejects unknown fields.
    workload_partial_export: bool = False


class BoundCapsule(_Strict):
    """The Run Capsule the operator says belongs to the workload."""

    run_id: str
    #: The capsule root an Evidence Bundle of the capsule signs: files its seal
    #: does not cover are left out, as the export leaves them out.
    capsule_hash: str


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
    #: Absent from the statement, not null, when no capsule was bound: a reader
    #: that predates the field still accepts an unbound statement.
    capsule: BoundCapsule | None = None


def _read(path: Path | bytes) -> bytes:
    if isinstance(path, bytes):  # already read, and bounded by who read it
        if len(path) > MAX_SOURCE_BYTES:
            raise RunAISourceError(f"an export is larger than {MAX_SOURCE_BYTES} bytes")
        return path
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
        raise RunAISourceError(f"{key} export is not acceptable JSON") from without_document(exc)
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
    seen: set[WorkloadRecord] = set()  # a list to compare with would be quadratic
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
        elif record in seen:
            counts["workload_duplicate"] += 1
        else:
            seen.add(record)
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
    capsule: BoundCapsule | None,
    detect_pages: bool = True,
) -> Derivation:
    if scope.source_version not in SUPPORTED_SOURCE_VERSIONS:
        raise RunAISourceError(
            f"unsupported source version; supported: {', '.join(SUPPORTED_SOURCE_VERSIONS)}"
        )
    counts = {name: 0 for name in Coverage.model_fields if not name.endswith("_partial_export")}
    workload_rows, workload_document = _rows(workloads, "workloads")
    audit_rows, audit_document = _rows(audit, "audit_logs")
    workload = _select_workload(workload_rows, scope, counts)
    records = _link_audit(audit_rows, scope, workload, counts)
    total = audit_document.get("total")
    partial = type(total) is int and total > len(audit_rows)
    # The workload API sends ``next`` only when more entries may follow. The audit API
    # sends it on every page, so there the ``total`` above is what counts.
    more_workloads = detect_pages and workload_document.get("next") is not None
    coverage = Coverage(
        **counts, audit_partial_export=partial, workload_partial_export=more_workloads
    )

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
            "workload_partial_export",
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
        caveats=[*CAVEATS, BINDING_CAVEAT] if capsule else list(CAVEATS),
        workload=workload,
        audit_records=records,
        capsule=capsule,
    )


def _bind_capsule(capsule_dir: Path) -> BoundCapsule:
    """The ``run_id`` and root of *capsule_dir*. The capsule is only read.

    Raises ``CapsuleSealInvalidError`` for a seal that does not verify, and
    :class:`RunAISourceError` when the directory cannot be read as a capsule.
    """
    from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
        CapsuleSealInvalidError,
        files_outside_seal,
        seal_is_valid_or_refuse,
    )

    name = capsule_dir.resolve().name
    try:
        # First: nothing below may read through a link the capsule holds.
        refuse_capsule_links(capsule_dir, operation="the capsule binding", capsule_name=name)
        seal_is_valid_or_refuse(capsule_dir)
        manifest = _bounded_yaml.safe_load(
            read_capsule_file(capsule_dir, "capsule.yaml", max_bytes=MAX_MANIFEST_BYTES)
        )
        run_id = _text(manifest.get("run_id")) if isinstance(manifest, dict) else None
        if run_id is None:
            raise RunAISourceError(f"capsule {name}: capsule.yaml has no run_id")
        outside = {item.path for item in files_outside_seal(capsule_dir)}
        root = capsule_root(
            capsule_dir, exclude=lambda p: p.relative_to(capsule_dir).as_posix() in outside
        )
    except (CapsuleSealInvalidError, RunAISourceError):
        raise  # both are ValueErrors and already say what is wrong
    except CapsuleLinkError as exc:
        raise RunAISourceError(str(exc)) from exc
    except (OSError, ValueError, CapsuleEntryError, yaml.YAMLError, RecursionError) as exc:
        raise RunAISourceError(f"capsule {name} cannot be read ({type(exc).__name__})") from exc
    return BoundCapsule(run_id=run_id, capsule_hash=root)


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
    capsule_dir: Path | None = None,
) -> dict[str, Any]:
    """Return a signed DSSE envelope about one workload. The sources are only read.

    With *capsule_dir*, the statement names that capsule's ``run_id`` and root.

    Raises :class:`RunAISourceError`, also for a capsule with a broken seal.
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
        capsule=_bind_for_import(capsule_dir) if capsule_dir is not None else None,
    )
    predicate = derivation.model_dump(mode="json")
    if derivation.capsule is None:
        del predicate["capsule"]
    if not derivation.coverage.workload_partial_export:
        del predicate["coverage"]["workload_partial_export"]
    statement = make_intoto_statement(
        PREDICATE_TYPE, SUBJECT_NAME, derivation.workload_source.sha256, predicate
    )
    return dsse_sign(statement, signer)


def _bind_for_import(capsule_dir: Path) -> BoundCapsule:
    from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError  # noqa: PLC0415

    try:
        return _bind_capsule(capsule_dir)
    except CapsuleSealInvalidError as exc:
        raise RunAISourceError(str(exc)) from exc


def _capsule_problem(binding: BoundCapsule, capsule_dir: Path) -> tuple[Status, str] | None:
    """Why *capsule_dir* is not the bound capsule; ``None`` when it is."""
    from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError  # noqa: PLC0415

    try:
        found = _bind_capsule(capsule_dir)
    except CapsuleSealInvalidError as exc:
        if exc.reason in ("unredacted", "seal_config_unusable"):
            return "UNKNOWN", "capsule_unreadable"
        return "INVALID", "capsule_seal_invalid"
    except RunAISourceError:
        return "UNKNOWN", "capsule_unreadable"
    return None if found == binding else ("INVALID", "capsule_mismatch")


def _bundle_problem(binding: BoundCapsule, bundle: Path) -> tuple[Status, str] | None:
    """Why *bundle* is not an Evidence Bundle of the bound capsule; ``None`` when it is.

    The bundle is verified whole. Its signer is not pinned here: what is checked
    is that it holds the bound capsule's bytes, which the trusted statement names.
    """
    from novafabric.evidence.bundle_verify import (  # noqa: PLC0415
        ARCHIVE_OPEN_ERRORS,
        DEFAULT_MAX_MEMBERS,
        DEFAULT_MAX_UNCOMPRESSED_BYTES,
        BundleArchiveError,
        verify_bundle_archive,
    )

    cannot_open: tuple[type[BaseException], ...] = (*ARCHIVE_OPEN_ERRORS, BundleArchiveError)
    if not bundle.is_file():  # a FIFO would block the open
        return "UNKNOWN", "bundle_unreadable"
    try:
        with zipfile.ZipFile(bundle) as zf:
            outcome = verify_bundle_archive(
                zf,
                max_uncompressed_bytes=DEFAULT_MAX_UNCOMPRESSED_BYTES,
                max_members=DEFAULT_MAX_MEMBERS,
            )
    except cannot_open:
        return "UNKNOWN", "bundle_unreadable"
    if not outcome.ok:
        return "INVALID", "bundle_invalid"
    # A verified bundle's subjects are exactly the runs its run statements sign.
    subject = outcome.manifest.get("subject")
    for entry in subject if isinstance(subject, list) else [subject]:
        if isinstance(entry, dict) and (entry.get("run_id"), entry.get("capsule_hash")) == (
            binding.run_id,
            binding.capsule_hash,
        ):
            return None
    return "INVALID", "capsule_not_in_bundle"


def _check_binding(
    claimed: Derivation, capsule_dir: Path | None, bundle: Path | None
) -> Verification:
    """The verdict on a re-derived statement, its capsule binding included."""
    supplied = capsule_dir is not None or bundle is not None
    problems: list[tuple[Status, str]] = []
    if claimed.capsule is None:
        if supplied:
            problems.append(("UNKNOWN", "statement_has_no_capsule_binding"))
    elif not supplied:
        problems.append(("UNKNOWN", "capsule_not_supplied"))
    else:
        if capsule_dir is not None:
            problem = _capsule_problem(claimed.capsule, capsule_dir)
            problems += [problem] if problem else []
        if bundle is not None:
            problem = _bundle_problem(claimed.capsule, bundle)
            problems += [problem] if problem else []
    invalid = [reason for status, reason in problems if status == "INVALID"]
    if invalid:
        return Verification(status="INVALID", reasons=invalid)
    status: Status = claimed.status
    if problems and status == "PASS":
        status = "UNKNOWN"
    return Verification(status=status, reasons=claimed.reasons + [r for _, r in problems])


def _open_envelope(
    envelope: Any, public_pem: bytes, check_payload: Callable[[bytes], None] | None = None
) -> tuple[Derivation, str]:
    if envelope["payloadType"] != DSSE_PAYLOAD_TYPE or len(envelope["signatures"]) != 1:
        raise ValueError("unexpected envelope")
    base64.b64decode(envelope["payload"], validate=True)
    statement = dsse_verify(
        envelope,
        lambda pae, sig: verify_with_pem(public_pem, pae, sig),
        check_payload=check_payload,
    )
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
    workload_export: Path | bytes | None = None,
    audit_export: Path | bytes | None = None,
    capsule_dir: Path | None = None,
    bundle: Path | None = None,
    check_payload: Callable[[bytes], None] | None = None,
) -> Verification:
    """Check a derived statement offline.

    ``PASS`` needs a pinned signer key, both sources present and unchanged, records
    that re-derive identically and a ``PASS`` recorded at derivation time. A
    statement that names a capsule also needs *capsule_dir* or an Evidence Bundle
    of it, and each one supplied must match. A bad signature or a mismatch is
    ``INVALID``; anything uncheckable is ``UNKNOWN``. An export is named by its path,
    or given as the bytes of the file. *check_payload* sees the signed payload before it
    is parsed: a ``ValueError`` from it makes the statement ``INVALID``, any other error
    is the caller's to handle.
    """
    if trusted_public_key_pem is None:
        return Verification(status="UNKNOWN", reasons=["no_trusted_signer_key"])
    try:
        claimed, subject = _open_envelope(envelope, trusted_public_key_pem, check_payload)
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
    rebuild = functools.partial(
        _build,
        workloads,
        audit,
        scope=claimed.scope,
        collected_at=claimed.collected_at,
        derived_at=claimed.derived_at,
        capsule=claimed.capsule,
    )
    try:
        expected = rebuild()
        # Signed before pages were detected: not tampered with, but not complete either.
        if expected != claimed and rebuild(detect_pages=False) == claimed:
            claimed = expected
    except RunAISourceError:
        return Verification(status="INVALID", reasons=["derivation_mismatch"])
    if expected != claimed:
        return Verification(status="INVALID", reasons=["derivation_mismatch"])
    return _check_binding(claimed, capsule_dir, bundle)


#: The words of :func:`verification_record`: a console must not say ``PASS`` of a check
#: made against a key the caller supplied (who holds it is not looked at).
_CHECK_WORDS: dict[str, str] = {"PASS": "consistent", "INVALID": "invalid", "UNKNOWN": "unknown"}


def verification_record(result: Verification) -> dict[str, object]:
    """*result* as ``verify --json`` of ``nova evidence runai`` and ``k8s-audit`` prints it."""
    return {"check": _CHECK_WORDS[result.status], "reasons": list(result.reasons)}
