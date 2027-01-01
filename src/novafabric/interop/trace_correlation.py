"""Which capsules and deliveries share a trace id (experimental). Read-only and offline.

One trace can arrive in several requests, one request can arrive twice and an export can
be sent twice. Every capsule still holds only what its own request carried.
:func:`correlate` reads capsules, and delivery receipts of
:mod:`novafabric.interop.otlp_delivery`, and lists what they have in common. It opens no
connection, writes nothing and changes no capsule. The report is not an evidence format.

What it reads:

* ``metadata["otlp.trace_ids"]``, which an import keeps only when asked to;
* ``extensions["io.novafabric.mlflow"]["trace_id"]`` of model and tool call records;
* ``metadata["otlp.request_digest"]`` and ``metadata["otlp.request_received_again"]``;
* the trace id the OTLP exporter derives from a run id.

Rules:

* A trace id is chosen by the sender. The same id in two capsules is listed and never
  joins them: nothing here says that two records describe one execution. No sender is
  recorded with a capsule, so an id from another sender cannot be told apart.
* Nothing is concluded about tool calls. A repeated delivery says that bytes arrived
  again, not how often an effect happened.
* The report holds ids, request digests and counts. No span text, name, prompt, token
  or address.
* What cannot be read is counted, not guessed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from novafabric._capsule_fs import CapsuleEntryError, open_capsule_file
from novafabric._capsule_manifest import read_capsule_manifest
from novafabric.eval.score_store import broken_seal_message
from novafabric.otel.genai_emitter import run_span_ids

REPORT_VERSION: Literal["0.1.0"] = "0.1.0"

#: Most capsules, and most delivery receipts, one report reads.
MAX_CAPSULES: Final = 10_000
MAX_DELIVERIES: Final = 10_000
#: Most source trace ids listed for one capsule; the rest are counted.
MAX_TRACE_IDS: Final = 32

_MAX_LINE_BYTES: Final = 16 * 1024 * 1024
_MAX_RECEIPT_BYTES: Final = 1024 * 1024
_CALL_STREAMS: Final = ("model-calls.jsonl", "tool-calls.jsonl")
_MLFLOW_EXTENSION: Final = "io.novafabric.mlflow"
_TRACE_ID = re.compile(r"[0-9a-f]{32}")
_MLFLOW_TRACE_ID = re.compile(r"tr-([0-9a-f]{32})")
_RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DIGEST = re.compile(r"[A-Za-z0-9:_=.-]{1,256}")
#: Final outcomes that leave the sender not knowing whether the data arrived.
_UNKNOWN_OUTCOMES: Final = frozenset({"sending", "unconfirmed"})
#: Final outcomes with an answer that the receiver took the data.
_ARRIVED_OUTCOMES: Final = frozenset({"accepted", "partial"})
_OUTCOMES: Final = (
    _UNKNOWN_OUTCOMES | _ARRIVED_OUTCOMES | {"rejected", "retryable", "unreachable"}
)

LIMITS: Final[tuple[str, ...]] = (
    "spans that were never sent cannot be seen",
    "an import keeps source trace ids only when asked to, or for MLflow spans",
    "no sender is recorded, so the same trace id from another sender looks the same",
    "span overlap between capsules is unknown",
)

Basis = Literal["sender_stated", "derived", "sender_observed"]
FindingCode = Literal[
    "repeated_request",
    "received_again",
    "same_id_unknown_scope",
    "source_id_is_export_id",
    "delivery_unknown",
    "possibly_duplicated",
]


class TraceCorrelationError(ValueError):
    """The input is refused: a link where a capsule or receipt is named, or over a limit."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CapsuleNode(_Frozen):
    run_id: str
    request_digest: str | None
    #: The id an OTLP export of this capsule carries. Derived, whether or not it was sent.
    export_trace_id: str
    source_trace_ids: tuple[str, ...]
    #: Ids over :data:`MAX_TRACE_IDS`.
    source_trace_ids_unlisted: int
    #: How often the request of this capsule arrived again without a new capsule.
    received_again: int


class Edge(_Frozen):
    #: ``capsule:<run id>`` or ``delivery:<delivery id>``.
    source: str
    #: ``source_trace:<id>`` or ``export_trace:<id>``.
    target: str
    basis: Basis


class Finding(_Frozen):
    code: FindingCode
    trace_id: str | None = None
    delivery_id: str | None = None
    #: Run ids, sorted. A run id appears twice when two capsule folders carry it.
    capsules: tuple[str, ...]


class ReadCounts(_Frozen):
    capsules: int
    unreadable: int
    seal_broken: int
    records_skipped: int
    deliveries: int
    deliveries_unreadable: int


class CorrelationReport(_Frozen):
    report_version: Literal["0.1.0"] = REPORT_VERSION
    capsules: tuple[CapsuleNode, ...]
    edges: tuple[Edge, ...]
    findings: tuple[Finding, ...]
    read: ReadCounts
    limits: tuple[str, ...] = LIMITS


class _Unreadable(Exception):
    pass


class _SealBroken(Exception):
    pass


def _lines(capsule_dir: Path, name: str) -> Iterator[bytes | None]:
    """The lines of stream *name*; ``None`` stands for a line over the limit."""
    try:
        handle = open_capsule_file(capsule_dir, name, operation="trace correlation")
    except FileNotFoundError:
        return
    with handle:
        too_long = False
        while chunk := handle.readline(_MAX_LINE_BYTES + 1):
            ended = chunk.endswith(b"\n")
            if too_long or len(chunk) > _MAX_LINE_BYTES:
                if not too_long:
                    yield None
                too_long = not ended
                continue
            yield chunk


def _call_trace_ids(capsule_dir: Path) -> tuple[set[str], int]:
    """The MLflow trace ids of the call records, and the number of lines skipped."""
    found: set[str] = set()
    skipped = 0
    for name in _CALL_STREAMS:
        for line in _lines(capsule_dir, name):
            if line is None:
                skipped += 1
                continue
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                skipped += 1
                continue
            extensions = record.get("extensions") if isinstance(record, dict) else None
            kept = extensions.get(_MLFLOW_EXTENSION) if isinstance(extensions, dict) else None
            stated = kept.get("trace_id") if isinstance(kept, dict) else None
            if isinstance(stated, str) and (match := _MLFLOW_TRACE_ID.fullmatch(stated)):
                found.add(match[1])
    return found, skipped


def _capsule(capsule_dir: Path) -> tuple[CapsuleNode, int]:
    """The node of one capsule, and the number of record lines skipped."""
    try:
        if broken_seal_message(capsule_dir):
            raise _SealBroken
        manifest = read_capsule_manifest(capsule_dir, operation="trace correlation")
        if manifest is None:
            raise _Unreadable
        run_id = manifest.data.get("run_id")
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise _Unreadable
        metadata = manifest.data.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        ids, skipped = _call_trace_ids(capsule_dir)
    except (_SealBroken, _Unreadable):
        raise
    except (OSError, CapsuleEntryError, ValueError, RecursionError) as exc:
        raise _Unreadable from exc

    kept = metadata.get("otlp.trace_ids")
    if isinstance(kept, str):
        ids.update(part for part in kept.split(",") if _TRACE_ID.fullmatch(part))
    ids.discard("0" * 32)
    digest = metadata.get("otlp.request_digest")
    again = str(metadata.get("otlp.request_received_again", "0"))
    listed = sorted(ids)
    node = CapsuleNode(
        run_id=run_id,
        request_digest=digest if isinstance(digest, str) and _DIGEST.fullmatch(digest) else None,
        export_trace_id=run_span_ids(run_id)[0],
        source_trace_ids=tuple(listed[:MAX_TRACE_IDS]),
        source_trace_ids_unlisted=max(0, len(listed) - MAX_TRACE_IDS),
        received_again=int(again) if again.isascii() and again.isdigit() and len(again) < 10 else 0,
    )
    return node, skipped


class _Delivery(BaseModel):
    """The fields of a delivery receipt that are read. Others, the address among them, not."""

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    receipt_version: Literal[1]
    delivery_id: str
    run_id: str
    outcome: str
    #: True when any attempt may have arrived, not only the last one.
    possibly_delivered: bool = False
    possibly_duplicated: bool


def _delivery(path: Path) -> _Delivery:
    try:
        with open_capsule_file(path.parent, path.name, operation="trace correlation") as handle:
            data = handle.read(_MAX_RECEIPT_BYTES + 1)
        if len(data) > _MAX_RECEIPT_BYTES:
            raise _Unreadable
        receipt = _Delivery.model_validate_json(data)
    except (OSError, CapsuleEntryError, ValueError) as exc:
        raise _Unreadable from exc
    if (
        not _RUN_ID.fullmatch(receipt.delivery_id)
        or not _RUN_ID.fullmatch(receipt.run_id)
        or receipt.outcome not in _OUTCOMES
    ):
        raise _Unreadable
    return receipt


def _bounded(paths: Iterable[str | Path], limit: int, what: str) -> list[Path]:
    """*paths* as a list, each once. Refused over *limit* or for a symbolic link."""
    found: dict[Path, Path] = {}
    for raw in paths:
        path = Path(raw)
        try:
            link = path.is_symlink()
        except OSError:  # before 3.14: a folder above cannot be searched
            link = False  # the read fails too, and is counted as unreadable
        if link:
            raise TraceCorrelationError(f"{what} {path.name} is a symbolic link")
        try:
            # One folder written two ways is one capsule, not two with the same ids.
            key = path.resolve()
        except (OSError, RuntimeError):  # RuntimeError: a link loop before 3.13
            key = path
        found.setdefault(key, path)
        if len(found) > limit:
            raise TraceCorrelationError(f"more than {limit} {what}s; give fewer")
    return list(found.values())


def _shared(nodes: list[CapsuleNode]) -> list[Finding]:
    """The findings that follow from the capsules alone."""
    by_digest: dict[str, list[str]] = {}
    by_trace: dict[str, list[str]] = {}
    exported: dict[str, str] = {node.export_trace_id: node.run_id for node in nodes}
    findings: list[Finding] = []
    for node in nodes:
        if node.request_digest is not None:
            by_digest.setdefault(node.request_digest, []).append(node.run_id)
        if node.received_again:
            findings.append(Finding(code="received_again", capsules=(node.run_id,)))
        for trace_id in node.source_trace_ids:
            by_trace.setdefault(trace_id, []).append(node.run_id)
            origin = exported.get(trace_id)
            if origin is not None and origin != node.run_id:
                findings.append(
                    Finding(
                        code="source_id_is_export_id",
                        trace_id=trace_id,
                        capsules=tuple(sorted((origin, node.run_id))),
                    )
                )
    findings += [
        Finding(code="repeated_request", capsules=tuple(sorted(runs)))
        for runs in by_digest.values()
        if len(runs) > 1
    ]
    findings += [
        Finding(code="same_id_unknown_scope", trace_id=trace_id, capsules=tuple(sorted(runs)))
        for trace_id, runs in by_trace.items()
        if len(runs) > 1
    ]
    return findings


def correlate(
    capsules: Iterable[str | Path],
    *,
    deliveries: Iterable[str | Path] = (),
    max_capsules: int = MAX_CAPSULES,
) -> CorrelationReport:
    """List what *capsules* and the delivery receipt files *deliveries* have in common.

    A capsule or receipt that cannot be read is counted in ``read`` and the report goes
    on; so is a capsule whose seal does not verify, which is left out.

    Raises:
        TraceCorrelationError: a named path is a symbolic link, or there are more than
            *max_capsules* capsules or :data:`MAX_DELIVERIES` receipts. Nothing is cut
            without saying so.
    """
    if not 1 <= max_capsules <= MAX_CAPSULES:
        raise TraceCorrelationError(f"max_capsules must be from 1 to {MAX_CAPSULES}")
    capsule_dirs = _bounded(capsules, max_capsules, "capsule")
    receipts = _bounded(deliveries, MAX_DELIVERIES, "delivery receipt")

    nodes: list[CapsuleNode] = []
    unreadable = seal_broken = skipped = 0
    for capsule_dir in capsule_dirs:
        try:
            node, lost = _capsule(capsule_dir)
        except _SealBroken:
            seal_broken += 1
        except _Unreadable:
            unreadable += 1
        else:
            nodes.append(node)
            skipped += lost
    nodes.sort(key=lambda node: (node.run_id, node.request_digest or ""))

    edges = {
        Edge(source=f"capsule:{n.run_id}", target=f"source_trace:{t}", basis="sender_stated")
        for n in nodes
        for t in n.source_trace_ids
    }
    edges |= {
        Edge(
            source=f"capsule:{n.run_id}",
            target=f"export_trace:{n.export_trace_id}",
            basis="derived",
        )
        for n in nodes
    }
    findings = _shared(nodes)
    sent = receipts_unreadable = 0
    for path in receipts:
        try:
            receipt = _delivery(path)
        except _Unreadable:
            receipts_unreadable += 1
            continue
        sent += 1
        trace_id = run_span_ids(receipt.run_id)[0]
        edges.add(
            Edge(
                source=f"delivery:{receipt.delivery_id}",
                target=f"export_trace:{trace_id}",
                basis="sender_observed",
            )
        )
        codes: list[FindingCode] = []
        if receipt.outcome in _UNKNOWN_OUTCOMES or (
            # A later refusal does not undo an earlier attempt that got no answer.
            receipt.possibly_delivered and receipt.outcome not in _ARRIVED_OUTCOMES
        ):
            codes.append("delivery_unknown")
        if receipt.possibly_duplicated:
            codes.append("possibly_duplicated")
        findings += [
            Finding(
                code=code,
                trace_id=trace_id,
                delivery_id=receipt.delivery_id,
                capsules=(receipt.run_id,),
            )
            for code in codes
        ]

    return CorrelationReport(
        capsules=tuple(nodes),
        edges=tuple(sorted(edges, key=lambda e: (e.source, e.target, e.basis))),
        findings=tuple(
            sorted(
                set(findings),
                key=lambda f: (f.code, f.trace_id or "", f.delivery_id or "", f.capsules),
            )
        ),
        read=ReadCounts(
            capsules=len(nodes),
            unreadable=unreadable,
            seal_broken=seal_broken,
            records_skipped=skipped,
            deliveries=sent,
            deliveries_unreadable=receipts_unreadable,
        ),
    )
