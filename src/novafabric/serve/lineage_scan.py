"""Read the ``lineage.jsonl`` of each run a lineage route scans, a line at a time.

``GET /api/runs/{run_id}/run-lineage`` and ``/children`` look through every run, so a
file is never loaded whole. On a shared server a line over
:data:`MAX_LINEAGE_LINE_BYTES` is not parsed, and the matching lines of one answer are
held to :data:`MAX_LINEAGE_ANSWER_BYTES`. A local server has neither limit unless a
read limit is set (ADR-0339).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from novafabric._capsule_fs import open_capsule_member_or_none

MAX_LINEAGE_LINE_BYTES = 1_000_000
MAX_LINEAGE_ANSWER_BYTES = 8_000_000
#: The largest ``lineage.jsonl`` the validate route reads; it parses every line.
MAX_VALIDATE_LINEAGE_BYTES = 16_000_000
_DRAIN_BYTES = 65_536

logger = logging.getLogger(__name__)


class LineageAnswerTooLargeError(Exception):
    """The matching edges of one answer are over the byte limit."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"matching lineage edges are over {limit} bytes")
        self.limit = limit


@dataclass
class LineageScan:
    """One request's scan: what was left out, and how much matched."""

    bounded: bool
    skipped_lines: int = 0
    kept_bytes: int = 0

    def keep(self, size: int) -> None:
        """Count a line that goes into the answer.

        Raises:
            LineageAnswerTooLargeError: the answer is over the limit.
        """
        self.kept_bytes += size
        if self.bounded and self.kept_bytes > MAX_LINEAGE_ANSWER_BYTES:
            raise LineageAnswerTooLargeError(MAX_LINEAGE_ANSWER_BYTES)

    def records(self, capsule_dir: Path) -> Iterator[tuple[dict[str, Any], int]]:
        """The records of one run's ``lineage.jsonl``, each with its size in bytes.

        A linked, special or missing file has none.
        """
        handle = open_capsule_member_or_none(
            capsule_dir / "lineage.jsonl", operation="nova serve"
        )
        if handle is None:
            return
        try:
            with handle:
                yield from self._parse(handle)
        except OSError as exc:
            logger.warning("nova serve: lineage.jsonl of %r: %s", capsule_dir.name, exc)

    def _parse(self, handle: BinaryIO) -> Iterator[tuple[dict[str, Any], int]]:
        most = MAX_LINEAGE_LINE_BYTES if self.bounded else None
        while line := handle.readline(-1 if most is None else most + 1):
            if most is not None and len(line) > most and not line.endswith(b"\n"):
                while line and not line.endswith(b"\n"):  # the rest of it, unkept
                    line = handle.readline(_DRAIN_BYTES)
                self.skipped_lines += 1
                continue
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                record = json.loads(text)
            except (ValueError, RecursionError):
                record = None
            if isinstance(record, dict):
                yield record, len(line)
            else:
                self.skipped_lines += 1
