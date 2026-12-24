"""Which capsule ``nova mcp-proxy`` / ``nova api-proxy`` record into.

``NOVAFABRIC_CAPSULE_DIR`` means two things (review cli-b-15). Inside a capture child —
the process ``nova capture`` and every runner start, which also set
``NOVAFABRIC_SPAN_ID`` — it is the **active capsule**. In a user's shell it is the
documented capsule **store root** (``nova capture``, ``nova query``, ``nova retention``
read it so). Treating a store root as the active capsule wrote a capsule called
``capsules`` straight into the store, its streams mixed with every real capsule
directory.

Resolution, in order:

1. ``--capsule-dir`` — that capsule (created if missing);
2. ``NOVAFABRIC_CAPSULE_DIR`` with ``NOVAFABRIC_SPAN_ID`` — the active capsule of the
   capture this proxy runs inside;
3. ``NOVAFABRIC_CAPSULE_DIR`` alone — a store root: a fresh ULID capsule under it;
4. neither — a fresh ULID capsule under ``$PWD/.novafabric/runs/``.

A sealed capsule takes no more records, so naming one (rules 1 and 2) is refused.

Only ``nova capture`` scans a capsule for secrets when it finishes it, so a proxy that
records into any other capsule redacts each record before appending it.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import typer

from novafabric.capsule._manifest_write import is_sealed
from novafabric.capture._ulid import new_ulid
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.secrets import redact_record_line


class _RedactingWriter(CapsuleWriter):
    def _serialize(self, record: dict) -> str:  # type: ignore[type-arg]
        # A failure raises before anything is written: the record is lost, not leaked.
        return redact_record_line(super()._serialize(record))


def is_active_capsule(capsule_dir: Path) -> bool:
    """Whether *capsule_dir* is the capsule of the capture this process runs inside."""
    env_dir = os.environ.get("NOVAFABRIC_CAPSULE_DIR")
    return bool(
        env_dir
        and os.environ.get("NOVAFABRIC_SPAN_ID")
        and Path(env_dir).resolve() == capsule_dir.resolve()
    )


def proxy_writer(capsule_dir: Path) -> CapsuleWriter:
    """The writer a proxy appends to *capsule_dir* with."""
    # The active capsule is scanned when its capture finishes it.
    writer = CapsuleWriter if is_active_capsule(capsule_dir) else _RedactingWriter
    return writer(run_id=capsule_dir.name, base_dir=capsule_dir.parent)


_SPAN_ID_RE = re.compile(r"[0-9a-f]{16}")


def parse_span_id(span_id: str | None) -> str:
    """The parent span id: ``--span-id``, else ``$NOVAFABRIC_SPAN_ID``, else zeros.

    Every record carries it as ``parent_span_id``, which the tool-call and model-call
    schemas require to be 16 lowercase hex characters; any other value made every
    record of the session fail validation. Upper-case hex is lowered; anything else
    is refused before a capsule is created.
    """
    from_option = span_id is not None
    value = span_id if from_option else os.environ.get("NOVAFABRIC_SPAN_ID")
    if not value:
        return "0" * 16
    lowered = value.strip().lower()
    if not _SPAN_ID_RE.fullmatch(lowered):
        source = "--span-id" if from_option else "$NOVAFABRIC_SPAN_ID"
        raise typer.BadParameter(
            f"{source} must be 16 hex characters (an OTel span id), got {value!r}",
            param_hint="'--span-id'",
        )
    return lowered


def _unsealed(capsule_dir: Path, source: str) -> Path:
    """*capsule_dir*, named by *source*, when it can still be recorded into."""
    if is_sealed(capsule_dir):
        raise typer.BadParameter(
            f"capsule {capsule_dir} is sealed; recording into it would break the seal. "
            "Nothing was written. Name a capsule that is not sealed.",
            param_hint=f"'{source}'",
        )
    return capsule_dir


def resolve_proxy_capsule(explicit: Path | None) -> tuple[Path, bool]:
    """``(capsule_dir, freshly_allocated)`` for a proxy, by the rules above."""
    if explicit is not None:
        return _unsealed(explicit, "--capsule-dir"), False
    env_dir = os.environ.get("NOVAFABRIC_CAPSULE_DIR")
    if env_dir:
        if os.environ.get("NOVAFABRIC_SPAN_ID"):
            return _unsealed(Path(env_dir), "NOVAFABRIC_CAPSULE_DIR"), False
        return Path(env_dir) / new_ulid(), True
    return Path.cwd() / ".novafabric" / "runs" / new_ulid(), True
