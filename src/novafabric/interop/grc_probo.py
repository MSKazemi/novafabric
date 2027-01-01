"""Upload Evidence Bundle verification results to a Probo internal control (experimental).

:func:`upload_to_probo` takes the records of
:func:`novafabric.interop.grc_export.build_grc_record`, renders them as the same JSON
or CSV text :func:`~novafabric.interop.grc_export.write_grc_export` writes, and sends
that one file to Probo's ``uploadInternalControlEvidence`` mutation. Nothing else is
sent: the function does not take a path, so it cannot upload any other file.

Nothing in NovaFabric calls this by itself. The host must be named by the caller, the
connection is https unless the host is this machine, redirects and environment proxies
are not used, and the token is never written anywhere.

The request shape was written from Probo's source at the release
:data:`PROBO_SOURCE_RELEASE` (``pkg/cmd/evidence/upload/upload.go`` and
``pkg/cli/api/client.go``). It has **not been run against a Probo server**. Probo's
GraphQL schema changes often.

The mutation creates a new evidence item on every call, so the request is sent once
and never retried: when the answer is lost, the result says ``unconfirmed`` and the
caller looks in Probo before sending again.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import uuid
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import urlsplit

import httpx

from novafabric._safe_path import atomic_write_bytes
from novafabric.interop.grc_export import GrcFormat, GrcVerificationRecord, render_grc_export
from novafabric.interop.otlp_delivery import _check_outside_capsules
from novafabric.interop.otlp_export import (
    OtlpExportError,
    _check_endpoint,
    _check_headers,
    _NoTimeLimit,
    _TimeLimit,
)

#: The Probo release whose source the request shape was taken from.
PROBO_SOURCE_RELEASE: Final = "probod/v0.383.2"
GRAPHQL_PATH: Final = "/api/console/v1/graphql"
#: Probo's own default upper bound for an evidence file.
MAX_FILE_BYTES: Final = 50 * 1024 * 1024
RECEIPT_VERSION: Final = 1

_MUTATION: Final = (
    "mutation EvidenceUpload($input: UploadInternalControlEvidenceInput!) {"
    " uploadInternalControlEvidence(input: $input) { evidenceEdge { node { id state type } } } }"
)
_ID: Final = re.compile(r"[A-Za-z0-9_\-=]{1,128}")
_ERROR_CODE: Final = re.compile(r"[A-Z][A-Z0-9_]{0,39}")
#: GraphQL error codes of a refusal before the mutation runs. The first two are GraphQL's
#: own request checks; the others refuse the caller.
_REFUSED_BEFORE_RUNNING: Final = frozenset(
    {"GRAPHQL_PARSE_FAILED", "GRAPHQL_VALIDATION_FAILED", "UNAUTHENTICATED", "FORBIDDEN"}
)
_CONTENT_TYPE: Final[Mapping[str, str]] = {"json": "application/json", "csv": "text/csv"}
_MAX_REPLY_BYTES: Final = 64 * 1024

ProboStatus = Literal["accepted", "rejected", "unreachable", "unconfirmed"]


class ProboUploadError(ValueError):
    """The upload was refused before sending, or its receipt could not be written."""


@dataclass(frozen=True)
class ProboUploadResult:
    """What the one request established.

    ``accepted``: Probo answered with the id of a new evidence item. ``rejected``: it
    refused. ``unreachable``: no connection, nothing was sent. ``unconfirmed``: the
    request left and no usable answer came back; the file may or may not be there.
    """

    status: ProboStatus
    http_status: int | None
    evidence_id: str | None
    error_code: str | None
    file_name: str
    file_sha256: str
    receipt_path: Path


@dataclass(frozen=True)
class _Reply:
    status: ProboStatus
    http_status: int | None
    evidence_id: str | None = None
    error_code: str | None = None


def _read_answer(body: bytes, http_status: int) -> _Reply:
    """The GraphQL answer of a 200. Only an evidence id or a fixed code is kept."""
    try:
        document = json.loads(body)
        errors = document.get("errors")
        data = document.get("data")
    except (ValueError, AttributeError, RecursionError):
        return _Reply("unconfirmed", http_status)
    try:
        evidence_id = data["uploadInternalControlEvidence"]["evidenceEdge"]["node"]["id"]
    except (TypeError, KeyError):
        evidence_id = None
    if isinstance(evidence_id, str) and _ID.fullmatch(evidence_id):
        return _Reply("accepted", http_status, evidence_id=evidence_id)
    if not errors:
        return _Reply("unconfirmed", http_status)
    try:
        code = errors[0]["extensions"]["code"]
    except (TypeError, KeyError, IndexError):
        code = None
    if not (isinstance(code, str) and _ERROR_CODE.fullmatch(code)):
        code = None
    # An error can arrive after the item was stored. "rejected" invites a second send,
    # so it is said only for a code that means the mutation did not run.
    status: ProboStatus = "rejected" if code in _REFUSED_BEFORE_RUNNING else "unconfirmed"
    return _Reply(status, http_status, error_code=code)


def _send(
    url: str,
    token: str,
    fields: Mapping[str, str],
    upload: tuple[str, bytes, str],
    timeout_s: float,
) -> _Reply:
    """One GraphQL multipart request: ``operations``, ``map``, then the file."""
    status: int | None = None
    try:
        client = httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout_s)
    except OSError:
        return _Reply("unreachable", None)
    try:
        with (
            client,
            _TimeLimit(4 * timeout_s) as limit,
            client.stream(
                "POST",
                url,
                data=dict(fields),
                files={"0": upload},
                headers={"authorization": f"Bearer {token}", "accept-encoding": "identity"},
                extensions={"trace": limit.trace},
            ) as response,
        ):
            status = response.status_code
            if 300 <= status < 500:
                return _Reply("rejected", status)
            if status != 200:
                return _Reply("unconfirmed", status)
            reply = b""
            deadline = time.monotonic() + timeout_s
            for chunk in response.iter_raw():
                reply += chunk
                if len(reply) > _MAX_REPLY_BYTES or time.monotonic() > deadline:
                    return _Reply("unconfirmed", status)
    except (httpx.ConnectError, httpx.ConnectTimeout, _NoTimeLimit):
        return _Reply("unreachable", None)
    except (httpx.HTTPError, httpx.InvalidURL):
        return _Reply("unconfirmed", status)
    return _read_answer(reply, status)


def _check(
    origin: str,
    token: str,
    internal_control_id: str,
    allowed_hosts: Collection[str],
    receipt_dir: Path,
    timeout_s: float,
) -> str:
    """The request URL, after refusing anything unsafe. The token is never quoted."""
    url = origin.rstrip("/") + GRAPHQL_PATH
    try:
        _check_endpoint(url)
        if not token or any(c.isspace() for c in token):
            raise ProboUploadError("the token is empty or holds white space")
        _check_headers({"Authorization": f"Bearer {token}"})
        _check_outside_capsules(receipt_dir)
    except OtlpExportError as exc:
        raise ProboUploadError(str(exc)) from exc
    host = urlsplit(url).hostname
    if isinstance(allowed_hosts, str) or host not in {h.lower() for h in allowed_hosts}:
        raise ProboUploadError(f"the host {host} is not in allowed_hosts")
    if not _ID.fullmatch(internal_control_id):
        raise ProboUploadError("internal_control_id is not a Probo id")
    if not (math.isfinite(timeout_s) and timeout_s > 0):
        raise ProboUploadError("timeout_s must be a positive number of seconds")
    return url


def _write_receipt(path: Path, receipt: Mapping[str, Any], note: str) -> None:
    try:
        atomic_write_bytes(path, json.dumps(receipt, indent=2).encode("utf-8"), mode=0o600)
    except OSError as exc:
        raise ProboUploadError(f"cannot write the receipt {path}; {note}: {exc}") from exc


def upload_to_probo(
    records: Sequence[GrcVerificationRecord],
    origin: str,
    *,
    internal_control_id: str,
    token: str,
    allowed_hosts: Collection[str],
    receipt_dir: str | Path,
    fmt: GrcFormat = "json",
    timeout_s: float = 30.0,
) -> ProboUploadResult:
    """Send the verification records as one evidence file of one internal control.

    A record with any status is sent as it is: a ``failed`` or ``inconclusive`` result
    is evidence too, and Probo is told nothing about the control being met.

    Args:
        records: results of :func:`~novafabric.interop.grc_export.build_grc_record`.
        origin: where Probo is, such as ``https://eu.probo.com``; the GraphQL path is
            added. ``http`` is accepted for this machine only.
        internal_control_id: the Probo internal control that receives the evidence.
        token: an access token with the right to add evidence. Read it from your secret
            store; do not put it on a command line.
        allowed_hosts: the host of *origin* must be one of these.
        receipt_dir: an existing directory outside any capsule for the local receipt.
        fmt: ``json`` or ``csv``.
        timeout_s: bound on each network step.

    Raises:
        ProboUploadError: the input is refused (nothing is sent), or the receipt cannot
            be written (the message says whether the request had left).
    """
    directory = Path(receipt_dir)
    url = _check(origin, token, internal_control_id, allowed_hosts, directory, timeout_s)
    if not records:
        raise ProboUploadError("there is no record to send")
    content = render_grc_export(records, fmt).encode("utf-8")
    if len(content) > MAX_FILE_BYTES:
        raise ProboUploadError(f"the file is larger than {MAX_FILE_BYTES} bytes")
    digest = hashlib.sha256(content).hexdigest()
    name = f"novafabric-verification-{digest[:12]}.{fmt}"
    operations = {
        "query": _MUTATION,
        "operationName": "EvidenceUpload",
        "variables": {"input": {"internalControlId": internal_control_id, "file": None}},
    }
    fields = {
        "operations": json.dumps(operations),
        "map": json.dumps({"0": ["variables.input.file"]}),
    }
    parts = urlsplit(url)
    delivery_id = uuid.uuid4().hex
    path = directory / f"{delivery_id}.json"
    receipt: dict[str, Any] = {
        "receipt_version": RECEIPT_VERSION,
        "delivery_id": delivery_id,
        "destination": f"{parts.scheme}://{parts.netloc}",
        "internal_control_id": internal_control_id,
        "file_name": name,
        "file_sha256": digest,
        "record_statuses": dict(Counter(record.status for record in records)),
        "outcome": "sending",
        "http_status": None,
        "evidence_id": None,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
    }
    _write_receipt(path, receipt, "nothing was sent")
    reply = _send(url, token, fields, (name, content, _CONTENT_TYPE[fmt]), timeout_s)
    receipt.update(
        outcome=reply.status,
        http_status=reply.http_status,
        evidence_id=reply.evidence_id,
        finished_at=datetime.now(timezone.utc).isoformat(),
    )
    note = "nothing was sent" if reply.status == "unreachable" else "the request was sent"
    if reply.status != "unreachable":
        # The receipt on disk may still say "sending": the answer must not be lost.
        note += f", the answer was {reply.status}"
        if reply.evidence_id:
            note += f" with evidence id {reply.evidence_id}"
    _write_receipt(path, receipt, note)
    return ProboUploadResult(
        status=reply.status,
        http_status=reply.http_status,
        evidence_id=reply.evidence_id,
        error_code=reply.error_code,
        file_name=name,
        file_sha256=digest,
        receipt_path=path,
    )
