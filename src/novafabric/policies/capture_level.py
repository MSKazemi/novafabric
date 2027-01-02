"""Capture-level policy engine (cap-004, ADR-0066).

Four levels: minimal, standard, forensic, air_gapped.
Configured via NOVA_CAPTURE_LEVEL env var; default is standard.
"""

from __future__ import annotations

import logging
import os
from enum import Enum
from typing import Any


class CaptureLevel(str, Enum):
    """Four capture levels per scale-architecture ADR-004."""

    # "Today:" is what selecting the level does now; "Planned (unscheduled):" is not
    # implemented and has no release target yet. ``LEVEL_EFFECTS`` below is the full
    # statement. Only FORENSIC and AIR_GAPPED change capture today, and SDK/wire
    # model-call capture (``model-calls.jsonl``) stores full prompts and responses at
    # every level by default. Only FORENSIC also stores Anthropic thinking and other
    # non-text, non-tool reply blocks, aiohttp response bodies, OpenAI
    # with_raw_response replies, and the prompt and reply text of urllib.request calls.
    MINIMAL = "minimal"       # Today: same as STANDARD. Planned (unscheduled): metadata only
    STANDARD = "standard"     # Today: the default; digests on adapter/tool paths
    FORENSIC = "forensic"     # Today: also keeps tool payloads, state dicts, document text
    AIR_GAPPED = "air_gapped"  # Today: same as FORENSIC. Planned (unscheduled): no external calls


# Fields allowed per capture level.  Empty set means *all* fields are allowed.
CAPTURE_LEVEL_ALLOWLIST: dict[CaptureLevel, set[str]] = {
    CaptureLevel.MINIMAL: {
        "run_id",
        "event_type",
        "timestamp",
        "tenant_id",
        "capsule_id",
        "exit_code",
        "duration_ms",
    },
    CaptureLevel.STANDARD: {
        "run_id",
        "event_type",
        "timestamp",
        "tenant_id",
        "capsule_id",
        "exit_code",
        "duration_ms",
        "model_id",
        "provider",
        "input_tokens",
        "completion_tokens",
        "tool_name",
        "tool_result_summary",
    },
    # Empty = all fields allowed
    CaptureLevel.FORENSIC: set(),
    CaptureLevel.AIR_GAPPED: set(),
}

#: Levels whose selection changes what capture records today: the adapter,
#: tool-hook and record-façade paths also keep payloads (ADR-0066 Amendment 1,
#: ``capture/record.py::_payloads_enabled``). No other level changes capture.
PAYLOAD_LEVELS: frozenset[CaptureLevel] = frozenset(
    {CaptureLevel.FORENSIC, CaptureLevel.AIR_GAPPED}
)

#: The per-field allowlist above is applied by no capture path:
#: ``CaptureLevelPolicy.validate_event`` has no caller
#: (``tests/docs/test_capture_level_claims.py`` pins this).
ALLOWLIST_ENFORCED = False

#: What selecting each level does today — the honest counterpart of the allowlist.
LEVEL_EFFECTS: dict[CaptureLevel, str] = {
    CaptureLevel.MINIMAL: (
        "Same behaviour as standard. The metadata-only field allowlist is not "
        "applied by any capture path (planned)."
    ),
    CaptureLevel.STANDARD: (
        "Default. Adapter, tool-hook and record-façade paths keep digests, not "
        "payloads. Wire-level model calls still store full prompts and responses "
        "(aiohttp: not the responses; urllib.request: neither text; OpenAI "
        "with_raw_response: not the reply); "
        "the field allowlist is not applied (planned). OTLP trace ingest keeps span "
        "structure and keyed digests and withholds message content."
    ),
    CaptureLevel.FORENSIC: (
        "Adapter, tool-hook and record-façade paths also keep payloads (tool "
        "arguments and results, state dicts, document text). OTLP trace ingest also "
        "stores message content. Anthropic SDK capture also stores thinking and other "
        "reply blocks, aiohttp model-call response bodies, the reply of OpenAI "
        "with_raw_response calls, and the prompt and reply text of urllib.request "
        "model calls."
    ),
    CaptureLevel.AIR_GAPPED: (
        "Same as forensic, except that Anthropic thinking and other reply blocks, "
        "aiohttp response bodies, OpenAI with_raw_response replies and urllib.request "
        "prompt and reply text are not stored. External network calls are not blocked "
        "(planned), except those to the public Sigstore services (timestamp authority "
        "included), which are refused."
    ),
}


def level_enforcement() -> dict[str, dict[str, Any]]:
    """Per level: whether selecting it changes capture today, and how."""
    return {
        level.value: {"enforced": level in PAYLOAD_LEVELS, "effect": LEVEL_EFFECTS[level]}
        for level in CaptureLevel
    }


def unrecognised_level_error() -> str | None:
    """Why ``NOVA_CAPTURE_LEVEL`` is not a level, or None when it is one or unset.

    Capture carries on at ``standard``. Outbound calls are refused: the value may
    be a misspelt ``air_gapped``.
    """
    value = os.getenv("NOVA_CAPTURE_LEVEL", "")
    accepted = [level.value for level in CaptureLevel]
    if not value or value in accepted:
        return None
    return (
        "NOVA_CAPTURE_LEVEL is not a recognised level, so no Sigstore or Rekor call is made; "
        f"use one of {', '.join(accepted)} (spelt exactly), or unset it"
    )


# Fields exempt from the allowlist check at all levels.
_EXEMPT_FIELDS: frozenset[str] = frozenset(
    {"schema_version", "allowed_processing_regions"}
)


class CaptureLevelPolicy:
    """Enforces a capture level on incoming events.

    cap-004 / ADR-0066.
    """

    def __init__(self, level: CaptureLevel = CaptureLevel.STANDARD) -> None:
        self.level = level
        self._logger = logging.getLogger(__name__)

    def validate_event(self, event: dict[str, Any]) -> tuple[bool, str | None]:
        """Return (is_valid, rejection_reason).

        An empty allowlist means all fields are permitted (FORENSIC / AIR_GAPPED).
        Fields in _EXEMPT_FIELDS are always permitted.
        """
        if self.level in (CaptureLevel.FORENSIC, CaptureLevel.AIR_GAPPED):
            return True, None

        allowlist = CAPTURE_LEVEL_ALLOWLIST[self.level]
        forbidden = [
            k for k in event if k not in allowlist and k not in _EXEMPT_FIELDS
        ]
        if forbidden:
            return False, (
                f"Capture level {self.level.value} forbids fields: {forbidden}"
            )
        return True, None

    @classmethod
    def from_env(cls) -> CaptureLevelPolicy:
        """Read NOVA_CAPTURE_LEVEL env var; default standard."""
        level_str = os.getenv("NOVA_CAPTURE_LEVEL") or "standard"
        try:
            level = CaptureLevel(level_str)
        except ValueError:
            logging.getLogger(__name__).warning(
                "Unknown NOVA_CAPTURE_LEVEL=%r; using standard", level_str
            )
            level = CaptureLevel.STANDARD
        return cls(level)
