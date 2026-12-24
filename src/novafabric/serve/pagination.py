"""Shared pagination helpers for serve/server route groups (ADR-0199).

Two families live here:

* **Keyset cursors** — ``encode_keyset``/``decode_keyset`` wrap the opaque
  URL-safe base64 ``(created_at, run_id)`` cursor used by ``/api/runs`` and
  ``/api/runs/search`` (B-1). The cursor is deliberately opaque to clients;
  a malformed cursor decodes to ``None`` and the caller falls back to the
  first page rather than erroring.
* **Run-list order** — ``page_runs`` pages the run summaries of a capsule scan
  in the order of the runs index, so a cursor means the same with and without it.
* **Envelope helpers** — ``clamp_limit`` bounds a caller-supplied page size,
  ``page_envelope`` is the canonical ``{items, next_cursor, total,
  truncated}`` response shape for new paginated read endpoints.

Extracted from ``serve/app.py`` so routers (``serve/routers/*``) and the
``server/`` app can share one codec instead of re-implementing it inline.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

__all__ = [
    "MAX_PAGE_ITEMS",
    "clamp_limit",
    "decode_keyset",
    "decode_run_cursor",
    "encode_keyset",
    "page_envelope",
    "page_items",
    "page_runs",
]

#: Largest ``limit`` for the records of a run or the pairs of a diff (issue #270).
MAX_PAGE_ITEMS = 10_000


def encode_keyset(ts: str | None, run_id: str, directory: str | None = None) -> str:
    """Encode (timestamp, run_id) into an opaque URL-safe base64 string.

    ``ts`` is ``None`` for a run with no ``created_at``. ``directory`` is added
    only where :func:`page_runs` has to resume inside a tie.
    """
    position = {"ts": ts, "id": run_id}
    if directory is not None:
        position["dir"] = directory
    payload = json.dumps(position, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode()


def decode_keyset(cursor: str | None) -> tuple[str, str] | None:
    """Decode a cursor string. Returns (ts, run_id) or None if invalid/absent."""
    if not cursor:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode() + b"==")
        obj = json.loads(raw)
        return (obj["ts"], obj["id"])
    except Exception:  # noqa: BLE001 — any malformed cursor means "no cursor"
        return None


def decode_run_cursor(cursor: str | None) -> tuple[str | None, str, str | None] | None:
    """(created_at, run_id, directory) of a run-list cursor; ``None`` if invalid/absent."""
    if not cursor:
        return None
    try:
        obj = json.loads(base64.urlsafe_b64decode(cursor.encode() + b"=="))
        ts, run_id, directory = obj["ts"], obj["id"], obj.get("dir")
    except Exception:  # noqa: BLE001 — any malformed cursor means "no cursor"
        return None
    if not (
        isinstance(ts, str | None)
        and isinstance(run_id, str)
        and isinstance(directory, str | None)
    ):
        return None
    return ts, run_id, directory


def _run_position(run: dict[str, Any]) -> tuple[bool, str, str, str]:
    """Sort key of a run summary; a run list is in descending order of it.

    It is the runs index's ``created_at DESC, run_id DESC``, undated runs last.
    The values are compared as the text the index would store. The directory name
    separates two capsules that claim one run_id, which only a scan lists.
    """
    ts = run.get("created_at")
    return (
        ts is not None,
        "" if ts is None else str(ts),
        str(run.get("run_id")),
        Path(run.get("capsule_path") or "").name,
    )


def page_runs(
    runs: list[dict[str, Any]], cursor: str | None, *, limit: int, offset: int = 0
) -> tuple[list[dict[str, Any]], str | None]:
    """One page of *runs* and the cursor of the next, ``None`` on the last page.

    A valid *cursor* selects the page and *offset* is then ignored, as on the
    runs index.
    """
    ordered = sorted(runs, key=_run_position, reverse=True)
    after = decode_run_cursor(cursor)
    if after is not None:
        ts, run_id, directory = after
        # An earlier scan wrote "" for an undated run; keep such a cursor working.
        if ts == "" and not any(_run_position(r)[:3] == (True, "", run_id) for r in ordered):
            ts = None
        position = (ts is not None, ts or "", run_id, directory or "")
        size = 3 if directory is None else 4
        ordered = [r for r in ordered if _run_position(r)[:size] < position[:size]]
        offset = 0
    end = offset + limit
    page = ordered[offset:end]
    if not page or end >= len(ordered):
        return page, None
    dated, ts, run_id, directory = _run_position(page[-1])
    tied = _run_position(ordered[end])[:3] == (dated, ts, run_id)
    return page, encode_keyset(ts if dated else None, run_id, directory if tied else None)


def page_items(items: list[Any], offset: int, limit: int | None) -> list[Any]:
    """``items`` from *offset*, at most *limit* of them (all the rest when ``None``)."""
    return items[offset:] if limit is None else items[offset : offset + limit]


def clamp_limit(limit: int, max_: int) -> int:
    """Clamp a caller-supplied page size into [1, max_]."""
    return max(1, min(limit, max_))


def page_envelope(
    items: list[Any],
    next_cursor: Any | None = None,
    total: int | None = None,
    truncated: bool = False,
) -> dict[str, Any]:
    """Canonical paginated-response envelope for new read endpoints.

    ``next_cursor`` is ``None`` on the last page; ``total`` is an optional
    (possibly approximate) full count; ``truncated`` marks responses where a
    bounded read stopped before the underlying data was exhausted.
    """
    return {
        "items": items,
        "next_cursor": next_cursor,
        "total": total,
        "truncated": truncated,
    }
