"""Audit record and start-up warning for OTLP trace ingest that stores content.

By default OTLP trace ingest keeps span structure and keyed digests and
withholds message content (:mod:`novafabric.otel.content_gate`). With the
server's ``NOVA_CAPTURE_LEVEL`` set to ``forensic`` or ``air_gapped`` it stores
the content. This module makes that setting visible:

- :func:`warn_if_ingest_stores_content` logs one WARNING when ``nova serve``
  starts at such a level.
- :func:`record_content_stored` appends one ``otlp.ingest.content_stored``
  record to the dashboard audit log (:func:`novafabric.serve.audit.append`) for
  each ingest that wrote a capsule at such a level. A default ingest appends
  nothing, so the audit volume stays bounded by the opt-in.
- :func:`record_log_content_stored` does the same for OTLP log ingest, which
  stores bodies and attribute values when ``NOVAFABRIC_OTLP_LOGS_STORE_BODY`` is on.

The record holds identifiers and counts only: the capsule id, the capture level,
how many content values were stored, the call counts and the outcome. It never
holds a content value, a digest, a key id or an error text that could echo one.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from novafabric._command_line import quote
from novafabric.otel.content_gate import DIGESTS_RECORD_KEY, ContentMode
from novafabric.policies.capture_level import PAYLOAD_LEVELS, CaptureLevelPolicy
from novafabric.serve import audit

if TYPE_CHECKING:
    from novafabric.capture.finalize import FinalizeResult
    from novafabric.otel.genai_ingest import GenAIIngestResult

__all__ = [
    "CONTENT_STORED_ACTION",
    "FINALIZATION_FAILED",
    "content_fields_stored",
    "record_content_stored",
    "record_log_content_stored",
    "warn_if_ingest_stores_content",
]

_log = logging.getLogger(__name__)

#: Dashboard audit ``action`` of an OTLP trace ingest that stored content.
CONTENT_STORED_ACTION: Final[str] = "otlp.ingest.content_stored"

#: Dashboard audit ``action`` of an OTLP log ingest that stored content.
LOGS_CONTENT_STORED_ACTION: Final[str] = "otlp.logs.ingest.content_stored"

#: ``error`` of a record whose capsule was written but not finalized. Fixed
#: text: the finalization reason stays in the capsule's
#: ``metadata.finalization_error`` and is not copied into the audit log.
FINALIZATION_FAILED: Final[str] = (
    "finalization failed; the capsule was left unsealed (see metadata.finalization_error)"
)


def content_fields_stored(result: GenAIIngestResult) -> int:
    """How many content values *result* stores, across all its records.

    In ``full`` mode every stored content value is listed, with its digest
    block, under ``otlp.content_digests`` of its record; this counts those
    entries and reads no value.
    """
    total = 0
    for record in (*result.model_calls, *result.tool_calls):
        digests = record.get(DIGESTS_RECORD_KEY)
        if isinstance(digests, dict):
            total += len(digests)
    return total


def record_content_stored(
    result: GenAIIngestResult,
    *,
    capsule_id: str,
    actor_token_fp: str,
    finalized: FinalizeResult | None = None,
    write_error: BaseException | None = None,
) -> dict[str, Any] | None:
    """Append the ``otlp.ingest.content_stored`` audit record for one ingest.

    Returns ``None`` and writes nothing unless *result* was built in ``full``
    content mode. Otherwise one record is appended, whatever the outcome:

    - ``result: "ok"``: the capsule was written and finalized;
    - ``result: "error"`` with :data:`FINALIZATION_FAILED`: written but left
      unsealed because finalization failed (``finalized.unsealed_reason``);
    - ``result: "error"`` with ``capsule write failed: <exception type>``: the
      write raised (*write_error*); records may have reached the disk.

    A failure to append is logged and not raised: the ingest has already
    written its data, and failing the request would make the exporter send the
    same content again.
    """
    if result.content_mode != ContentMode.FULL.value:
        return None
    level = CaptureLevelPolicy.from_env().level.value
    outcome = "ok"
    error: str | None = None
    if write_error is not None:
        outcome = "error"
        error = f"capsule write failed: {type(write_error).__name__}"
    elif finalized is not None and finalized.unsealed_reason is not None:
        outcome = "error"
        error = FINALIZATION_FAILED
    try:
        return audit.append(
            action=CONTENT_STORED_ACTION,
            args={
                "capsule_id": capsule_id,
                "capture_level": level,
                "content_fields_stored": content_fields_stored(result),
                "model_call_count": result.model_call_count,
                "tool_call_count": len(result.tool_calls),
            },
            cli_equivalent=f"NOVA_CAPTURE_LEVEL={quote(level)} nova serve",
            actor_token_fp=actor_token_fp,
            result=outcome,
            error=error,
            extra={"sealed": bool(finalized is not None and finalized.sealed)},
            resource=f"capsule:{capsule_id}",
        )
    except Exception as exc:  # noqa: BLE001 — whatever it is, the data is written
        _log.warning(
            "dashboard audit append failed for %s: %s",
            CONTENT_STORED_ACTION,
            type(exc).__name__,
        )
        return None


def record_log_content_stored(
    response: dict[str, Any], *, actor_token_fp: str
) -> dict[str, Any] | None:
    """Append the audit record of one log ingest that stored content.

    *response* is what the ingest answers. ``None`` and nothing written unless it
    stored records with their bodies. Counts only, and as for traces a failure to
    append is logged and not raised: the data is already written.
    """
    if not response.get("store_body") or not response.get("records_stored"):
        return None
    try:
        return audit.append(
            action=LOGS_CONTENT_STORED_ACTION,
            args={
                "records_stored": response["records_stored"],
                "redacted_fields": response.get("redacted_fields", 0),
                "linked_run_count": len(response.get("linked_runs", [])),
            },
            cli_equivalent="NOVAFABRIC_OTLP_LOGS_STORE_BODY=1 nova serve",
            actor_token_fp=actor_token_fp,
        )
    except Exception as exc:  # noqa: BLE001 — whatever it is, the data is written
        _log.warning(
            "dashboard audit append failed for %s: %s",
            LOGS_CONTENT_STORED_ACTION,
            type(exc).__name__,
        )
        return None


def warn_if_ingest_stores_content(log: logging.Logger | None = None) -> bool:
    """Log one WARNING when ``NOVA_CAPTURE_LEVEL`` makes OTLP trace ingest store content.

    Called once when ``nova serve`` starts. Returns whether it warned. The
    message names the level and how to turn content storage off; it logs no
    other environment value.
    """
    level = CaptureLevelPolicy.from_env().level
    if level not in PAYLOAD_LEVELS:
        return False
    (log or _log).warning(
        "NOVA_CAPTURE_LEVEL=%s: OTLP trace ingest (POST /api/otlp/v1/traces) will "
        "store message content, tool arguments and tool results in the capsules it "
        "writes; each such ingest is recorded as %s in the dashboard audit log. To "
        "keep structure and digests only, unset NOVA_CAPTURE_LEVEL (or set it to "
        "standard) and restart nova serve.",
        level.value,
        CONTENT_STORED_ACTION,
    )
    return True
