"""Refuse a capsule stream with more records than the CLI readers can hold.

The readers of ``nova replay``, ``nova diff`` and ``nova diagnose`` keep every
record of a stream as a parsed object. The smallest records cost far more in
memory than on disk (a 40 MB ``tool-calls.jsonl`` of 8-byte records needed more
than 4 GB), so a small capsule could exhaust the machine. Over the limit the
stream is refused whole: it is never read in part, so no result is ever computed
from a shortened record.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from novafabric._capsule_fs import CapsuleEntryError

__all__ = [
    "DEFAULT_MAX_STREAM_RECORDS",
    "ENV_MAX_STREAM_RECORDS",
    "TooManyRecordsError",
    "check_record_count",
]

_log = logging.getLogger(__name__)

DEFAULT_MAX_STREAM_RECORDS: Final[int] = 1_000_000
ENV_MAX_STREAM_RECORDS: Final[str] = "NOVAFABRIC_MAX_STREAM_RECORDS"


class TooManyRecordsError(CapsuleEntryError):
    """A stream holds more records than :func:`check_record_count` allows.

    A :class:`~novafabric._capsule_fs.CapsuleEntryError`, so a ``nova`` command
    that does not catch it prints one ``error:`` line, never a traceback.
    """

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        #: The refusal without the file's path, for a caller that names it itself.
        self.reason = reason


def _max_records() -> int:
    raw = os.environ.get(ENV_MAX_STREAM_RECORDS, "").strip()
    if not raw:
        return DEFAULT_MAX_STREAM_RECORDS
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        _log.warning(
            "%s=%r is not a positive whole number; using %d",
            ENV_MAX_STREAM_RECORDS, raw, DEFAULT_MAX_STREAM_RECORDS,
        )
        return DEFAULT_MAX_STREAM_RECORDS
    return value


def check_record_count(lines: Sequence[str] | Sequence[bytes], path: Path) -> None:
    """Raise when stream *path*, split into *lines*, has too many non-blank lines.

    Called before any line is parsed: parsing is what costs the memory.
    """
    limit = _max_records()
    if len(lines) <= limit:
        return
    count = sum(1 for line in lines if line.strip())
    if count > limit:
        reason = (
            f"holds {count} records, over the limit of {limit}; nothing was read from "
            f"it. Set {ENV_MAX_STREAM_RECORDS} to a higher number if this machine has "
            "the memory"
        )
        raise TooManyRecordsError(
            f"{path.name} in capsule {path.parent} {reason}.", reason=reason
        )
