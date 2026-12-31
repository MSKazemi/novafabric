"""Derived view that joins a client's model calls to Ray Serve receipts (experimental).

The client side is the capsules ``nova capture`` wrote where the requests were sent; the replica
side is the receipts of :mod:`novafabric.adapters.ray_serve`. The two sets are passed apart and
stay apart: a join holds what the client recorded and what the replica recorded, side by side, and
neither is added to the other. Nothing is written, no capsule is changed, and Ray is not imported.

The only thing both sides see is the ``X-Request-ID``. **The client can choose it**, so a join is a
correlation, not proof that the replica handled that call, and not evidence of which model
answered:

* ``correlated`` -- one client call carries the id, and either one receipt or one receipt of
  each role that the deployments of one application declared (an ingress and the model behind
  it);
* ``ambiguous`` -- anything else (a retry that reused it, two clients, a copied or forged id, a
  deployment that declares no role). Nothing is picked from them.

``source_trust`` says for each recorded fact where its recorder got it, which is not how true it
is.

A receipt can be dropped or never written, so a call without one does not show that the request
did not run; a receipt without a call may belong to a client whose capsules were not given. Give
the capsules of one client, or one tenant, and the receipts it may see: the join knows no tenant.

A client call is one model call: the HTTP attempts that an SDK makes underneath it are not
counted again (:mod:`novafabric.capture.record_roles`).

Capsules are read as in :mod:`novafabric.evidence.ray_attempts`: a partly copied one, one with a
broken or removed seal and two different copies of one ``run_id`` are not used. ``seal`` and
``signer`` say how each capsule used here is sealed.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from novafabric._capsule_fs import CapsuleRequiredFileError, read_required_capsule_file
from novafabric.capture.record_roles import classify_model_calls
from novafabric.evidence.ray_attempts import (
    DamagedCopy,
    RayConflict,
    RayRejected,
    RejectionReason,
    collect_deliveries,
    read_finished_capsule,
)

#: Same value as ``novafabric.adapters.ray_serve.EXTENSION_KEY``; not imported, so that reading
#: capsules does not load the capture stack.
EXTENSION_KEY = "io.novafabric.ray_serve"
_WIRE_RESPONSE = "io.novafabric.wire.response"
_SDK_ERROR = "io.novafabric.sdk_error"
#: What the Serve adapter accepts as a request id.
_REQUEST_ID = re.compile(r"[A-Za-z0-9._:\-]{1,128}")
_OPERATION = "Ray Serve join"
#: Largest ``model-calls.jsonl`` read; a larger one is refused, not cut.
_MAX_CALLS_BYTES = 256 * 1024 * 1024
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

#: ``observed``: the recording process saw it itself. ``ray_reported``: Ray told that process.
#: ``client_asserted`` / ``server_asserted``: text the caller, or the reply, chose.
#: ``user_code_asserted``: what the deployment's code declared.
SourceTrust = Literal[
    "observed", "ray_reported", "client_asserted", "server_asserted", "user_code_asserted"
]
_SOURCE_TRUST: dict[str, SourceTrust] = {
    **{f"client_call.{name}": "observed" for name in (
        "run_id", "digest", "model_call_id", "status"
    )},
    "client_call.request_id": "client_asserted",
    "client_call.requested_model": "client_asserted",
    "client_call.answered_model": "server_asserted",
    **{f"receipt.{name}": "observed" for name in (
        "run_id", "digest", "status", "outcome_scope", "model_files_digest"
    )},
    **{f"receipt.{name}": "ray_reported" for name in ("app_name", "deployment", "replica_id")},
    "receipt.request_id": "client_asserted",
    "receipt.multiplexed_model_id": "client_asserted",
    "receipt.configured_model_revision": "user_code_asserted",
    "receipt.declared_image_digest": "user_code_asserted",
    "receipt.declared_role": "user_code_asserted",
}


class ServeClientCall(BaseModel):
    """One model call as the client's capsule records it."""

    run_id: str
    digest: str
    seal: str | None = None
    signer: str | None = None
    model_call_id: str | None = None
    #: From the reply's ``x-request-id``; ``None`` when the capsule holds none.
    request_id: str | None = None
    #: What the client asked for, and what the answer named. Both are claims.
    requested_model: str | None = None
    answered_model: str | None = None
    status: str | None = None


class ServeReceipt(BaseModel):
    """One request as a replica recorded it (:mod:`novafabric.adapters.ray_serve`)."""

    run_id: str
    digest: str
    seal: str | None = None
    signer: str | None = None
    request_id: str | None = None
    app_name: str | None = None
    deployment: str | None = None
    replica_id: str | None = None
    #: The caller chose it: not proof of which model answered.
    multiplexed_model_id: str | None = None
    #: Both as the deployment declared them; neither was checked against what was loaded.
    configured_model_revision: str | None = None
    declared_image_digest: str | None = None
    #: Which part of the application the deployment says it is.
    declared_role: Literal["ingress", "model"] | None = None
    #: Of the model files the replica process read, at a path the deployment named. It is not
    #: shown that these files were loaded.
    model_files_digest: str | None = None
    status: str
    outcome_scope: str | None = None


class ServeJoin(BaseModel):
    request_id: str
    outcome: Literal["correlated", "ambiguous"]
    client_calls: list[ServeClientCall]
    receipts: list[ServeReceipt]


class ServeJoinReport(BaseModel):
    #: By ``request_id``.
    joins: list[ServeJoin]
    client_calls_without_receipt: list[ServeClientCall]
    receipts_without_client_call: list[ServeReceipt]
    #: Both sides together.
    conflicts: list[RayConflict]
    rejected: list[RayRejected] = Field(default_factory=list)
    duplicate_deliveries: int
    #: What joins rest on. The client chooses the id.
    basis: Literal["request_id"] = "request_id"
    #: Receipts can be dropped or never written.
    receipts_are: Literal["samples"] = "samples"
    #: No model name, revision or image here is a verified artifact, and a
    #: ``model_files_digest`` does not show which weights answered.
    weights: Literal["not_verified"] = "not_verified"
    #: ``"client_call.<field>"`` and ``"receipt.<field>"``: where each recorded value came
    #: from. A seal does not raise any of these.
    source_trust: dict[str, SourceTrust] = Field(default_factory=lambda: dict(_SOURCE_TRUST))


class _Client(BaseModel):
    run_id: str
    digest: str
    calls: list[ServeClientCall]


def join_serve_evidence(
    client_capsules: Iterable[Path], replica_capsules: Iterable[Path]
) -> ServeJoinReport:
    """Join the model calls of *client_capsules* to the receipts in *replica_capsules*."""
    clients, client_conflicts, client_rejected, client_repeats = collect_deliveries(
        client_capsules, _read_client
    )
    receipts, replica_conflicts, replica_rejected, replica_repeats = collect_deliveries(
        replica_capsules, _read_receipt
    )

    by_call: dict[str, list[ServeClientCall]] = {}
    by_receipt: dict[str, list[ServeReceipt]] = {}
    calls_without: list[ServeClientCall] = []
    receipts_without: list[ServeReceipt] = []
    for client in clients:
        for call in client.calls:
            if call.request_id is None:
                calls_without.append(call)
            else:
                by_call.setdefault(call.request_id, []).append(call)
    for receipt in receipts:
        if receipt.request_id is None:
            receipts_without.append(receipt)
        else:
            by_receipt.setdefault(receipt.request_id, []).append(receipt)

    joins = []
    for request_id in sorted(by_call.keys() | by_receipt.keys()):
        calls, found = by_call.get(request_id, []), by_receipt.get(request_id, [])
        if not found:
            calls_without += calls
        elif not calls:
            receipts_without += found
        else:
            joins.append(ServeJoin(
                request_id=request_id,
                outcome=_outcome(calls, found),
                client_calls=sorted(calls, key=_call_order),
                receipts=sorted(found, key=lambda r: r.run_id),
            ))
    return ServeJoinReport(
        joins=joins,
        client_calls_without_receipt=sorted(calls_without, key=_call_order),
        receipts_without_client_call=sorted(receipts_without, key=lambda r: r.run_id),
        conflicts=client_conflicts + replica_conflicts,
        rejected=sorted(
            client_rejected + replica_rejected, key=lambda item: (item.name, item.reason)
        ),
        duplicate_deliveries=client_repeats + replica_repeats,
    )


def _outcome(
    calls: list[ServeClientCall], found: list[ServeReceipt]
) -> Literal["correlated", "ambiguous"]:
    if len(calls) != 1:
        return "ambiguous"
    if len(found) == 1:
        return "correlated"
    roles, apps = [r.declared_role for r in found], {r.app_name for r in found}
    one_of_each = None not in roles and len(set(roles)) == len(roles)
    return "correlated" if one_of_each and len(apps) == 1 and None not in apps else "ambiguous"


def _role(value: Any) -> Literal["ingress", "model"] | None:
    return value if value in ("ingress", "model") else None


def _call_order(call: ServeClientCall) -> tuple[str, str]:
    return call.run_id, call.model_call_id or ""


def _text(value: Any) -> str | None:
    """A recorded fact; the adapter writes ``unknown`` for one it could not read."""
    return value if isinstance(value, str) and value and value != "unknown" else None


def _sha256(value: Any) -> str | None:
    return value if isinstance(value, str) and _DIGEST.fullmatch(value) else None


def _identifier(value: Any) -> str | None:
    found = _text(value)
    return found if found is not None and _REQUEST_ID.fullmatch(found) else None


def _read_receipt(
    capsule_dir: Path,
) -> ServeReceipt | DamagedCopy | RayRejected | RejectionReason:
    read = read_finished_capsule(capsule_dir)
    if not isinstance(read, tuple):
        return read
    manifest, digest, seal = read
    extensions = manifest.get("extensions")
    facet = extensions.get(EXTENSION_KEY) if isinstance(extensions, dict) else None
    run_id, status = manifest.get("run_id"), manifest.get("status")
    if not (isinstance(facet, dict) and isinstance(run_id, str) and isinstance(status, str)):
        return "not_a_serve_receipt"
    return ServeReceipt(
        run_id=run_id,
        digest=digest,
        seal=seal.reason,
        signer=seal.signer,
        request_id=_identifier(facet.get("request_id")),
        status=status,
        model_files_digest=_sha256(facet.get("model_files_digest")),
        declared_role=_role(facet.get("declared_role")),
        **{
            key: _text(facet.get(key))
            for key in (
                "app_name", "deployment", "replica_id", "multiplexed_model_id",
                "configured_model_revision", "declared_image_digest", "outcome_scope",
            )
        },
    )


def _read_client(
    capsule_dir: Path,
) -> _Client | DamagedCopy | RayRejected | RejectionReason:
    read = read_finished_capsule(capsule_dir)
    if not isinstance(read, tuple):
        return read
    manifest, digest, seal = read
    extensions = manifest.get("extensions")
    run_id = manifest.get("run_id")
    # A receipt is what the replica saw; it is never taken as the client's evidence.
    if isinstance(extensions, dict) and EXTENSION_KEY in extensions:
        return "not_a_client_capsule"
    if not isinstance(run_id, str):
        return "not_a_client_capsule"
    try:
        data = read_required_capsule_file(
            capsule_dir, "model-calls.jsonl", operation=_OPERATION, max_bytes=_MAX_CALLS_BYTES
        )
        records = [json.loads(line) for line in (data or b"").splitlines() if line.strip()]
    except (CapsuleRequiredFileError, ValueError, RecursionError):
        return "unreadable"
    if not all(isinstance(record, dict) for record in records):
        return "unreadable"
    roles = classify_model_calls(records)
    attempts: dict[str, list[dict[str, Any]]] = {}
    for record, role in zip(records, roles):
        if not role.counts and role.logical_call_id:
            attempts.setdefault(role.logical_call_id, []).append(record)
    calls = []
    for record, role in zip(records, roles):
        if not role.counts:
            continue
        # The reply's own id; without one, the id its HTTP attempts agree on.
        ids = _reply_ids(record) or {
            found
            for attempt in attempts.get(role.logical_call_id or "", [])
            for found in _reply_ids(attempt)
        }
        calls.append(ServeClientCall(
            run_id=run_id,
            digest=digest,
            seal=seal.reason,
            signer=seal.signer,
            model_call_id=_text(record.get("model_call_id")),
            request_id=ids.pop() if len(ids) == 1 else None,
            requested_model=_text(record.get("gen_ai.request.model")),
            answered_model=_text(record.get("gen_ai.response.model")),
            status=_text(record.get("status")),
        ))
    return _Client(run_id=run_id, digest=digest, calls=calls)


def _reply_ids(record: dict[str, Any]) -> set[str]:
    """The request ids this record holds: of an SDK reply, an SDK error, or the recorded
    HTTP response headers."""
    extensions = record.get("extensions")
    extensions = extensions if isinstance(extensions, dict) else {}
    found = [record.get("provider_request_id")]
    error = extensions.get(_SDK_ERROR)
    if isinstance(error, dict):
        found.append(error.get("request_id"))
    wire = extensions.get(_WIRE_RESPONSE)
    headers = wire.get("headers") if isinstance(wire, dict) else None
    for pair in headers if isinstance(headers, list) else []:
        if isinstance(pair, list) and len(pair) == 2 and str(pair[0]).lower() == "x-request-id":
            found.append(pair[1])
    return {identifier for value in found if (identifier := _identifier(value))}
