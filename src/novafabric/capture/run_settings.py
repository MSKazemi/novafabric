"""The capture variables a run fixes when it starts (internal).

``NOVA_CAPTURE_LEVEL``, ``NOVAFABRIC_CAPTURE_WIRE_RESPONSES`` and
``NOVAFABRIC_CAPTURE_MEDIA`` are read once per run, by the run's
:class:`~novafabric.capture.capsule.CapsuleWriter`. Every capture hook asks
:func:`run_settings`, so nothing the workload does to its environment afterwards
changes what the run keeps. Code with no run live reads them when asked.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Final

from novafabric.policies.capture_level import CaptureLevel, CaptureLevelPolicy

#: Switch: ``off``/``0``/``false``/``no`` records no wire response bodies.
WIRE_RESPONSES_ENV: Final[str] = "NOVAFABRIC_CAPTURE_WIRE_RESPONSES"
#: Switch: ``1`` stores media bytes (ADR-0125).
MEDIA_CAPTURE_ENV: Final[str] = "NOVAFABRIC_CAPTURE_MEDIA"
_OFF_VALUES = frozenset({"off", "0", "false", "no"})
_ON_VALUES = frozenset({"", "on", "1", "true", "yes"})
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunSettings:
    level: CaptureLevel
    #: The "off" value the wire switch held, or ``None`` when bodies are recorded.
    wire_off: str | None
    #: Media bytes are stored, not only their digests.
    media: bool = False


def read_run_settings() -> RunSettings:
    """The settings as the environment holds them now. Never raises."""
    wire = os.environ.get(WIRE_RESPONSES_ENV, "").strip().lower()
    if wire not in _OFF_VALUES | _ON_VALUES:
        # Someone who set this meant to limit what is kept, so an unreadable value
        # records less, not more. Capture itself carries on.
        _log.warning(
            "capture: unknown %s value; wire response bodies are not recorded "
            "(use on or off)",
            WIRE_RESPONSES_ENV,
        )
        wire = "off"
    return RunSettings(
        level=CaptureLevelPolicy.from_env().level,
        wire_off=wire if wire in _OFF_VALUES else None,
        media=os.environ.get(MEDIA_CAPTURE_ENV) == "1",
    )


def run_settings(writer: Any = None) -> RunSettings:
    """The settings of the run *writer* records.

    Without a writer that has them: those of the capture whose scope this is, else
    of the live capture an unbound record can reach, else :func:`read_run_settings`.
    """
    settings = getattr(writer, "run_settings", None)
    if isinstance(settings, RunSettings):
        return settings
    from novafabric.capture.event_recorder import get_current_writer
    from novafabric.capture.hooks._lifecycle import peek_captures

    settings = getattr(get_current_writer(), "run_settings", None)
    if isinstance(settings, RunSettings):
        return settings
    # A record can be written as a call is collected, so this never takes a lock.
    live = sorted((c for c in peek_captures() if c.live), key=lambda c: not c.process_wide)
    settings = getattr(live[0].writer, "run_settings", None) if live else None
    return settings if isinstance(settings, RunSettings) else read_run_settings()
