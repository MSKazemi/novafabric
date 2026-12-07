"""Where a sealed capsule first stops matching its seal (issue #74).

``nova verify`` checks the ADR-0251 ``evidence_digests``: **one sha256 per
file**, made at seal time. No per-record digest exists, so an edited, removed or
reordered record cannot be located from the seal, and this module never guesses:
``index`` is ``None`` and ``granularity`` is ``"file"``.

One case is provable. When the bytes up to a line boundary of an event stream
still hash to the sealed sha256, those bytes are the sealed file and everything
after them was appended later: ``index`` is then the 0-based position (among the
file's non-blank lines) of the first appended record and ``granularity`` is
``"record"``. This is claimed only when the seal's signature verified, since an
unverified payload's digest proves nothing about what was sealed.

What it adds is a name for the divergence an auditor reads first: the first
evidence file that is modified or missing, preferring the capsule's event
streams (model calls, tool calls, trace, …) over other files, each group in
capsule-relative path order. The seal records no time order between files, so
"first" is this fixed precedence, not a claim about when the edit happened.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from novafabric._capsule_fs import CapsuleEntryError, open_capsule_file
from novafabric._oneline import PATH_LIMIT, one_line

if TYPE_CHECKING:
    from novafabric.trust.novaseal.capsule_verify import CapsuleBinding

#: Default event-stream file -> (stream key, event type). The keys match
#: ``nova diff``'s ``first_divergence.stream`` where the two overlap.
EVENT_STREAM_FILES: dict[str, tuple[str, str]] = {
    "model-calls.jsonl": ("model_calls", "model_call"),
    "tool-calls.jsonl": ("tool_calls", "tool_call"),
    "trace.jsonl": ("trace", "span"),
    "network_events.jsonl": ("network_events", "network_event"),
    "file_events.jsonl": ("file_events", "file_event"),
    "human_approvals.jsonl": ("human_approvals", "human_approval"),
    "assets.jsonl": ("assets", "asset"),
}
GRANULARITY_FILE = "file"
GRANULARITY_RECORD = "record"
#: Longest piece of one line held in memory while hashing.
_LINE_CHUNK = 1 << 20


def _appended_records(capsule_dir: Path, rel: str, sealed: str) -> tuple[int, int] | None:
    """``(records sealed, records appended)`` if *rel* only grew since sealing.

    Looks for a line boundary (just before or just after a newline, or the start
    of the file) where the running sha256 equals *sealed*. None when there is no
    such boundary, no non-blank line follows it, or the file cannot be read.
    """
    digest = hashlib.sha256()
    total = 0
    kept: int | None = None

    def matches() -> bool:
        return "sha256:" + digest.hexdigest() == sealed

    if matches():  # the sealed file was empty
        kept = 0
    has_content = False
    try:
        with open_capsule_file(capsule_dir, rel, operation="nova verify") as handle:
            while piece := handle.readline(_LINE_CHUNK):
                has_content = has_content or bool(piece.strip())
                if not piece.endswith(b"\n"):
                    digest.update(piece)
                    continue
                digest.update(piece[:-1])
                if kept is None and matches():  # sealed without a final newline
                    kept = total + has_content
                digest.update(b"\n")
                total += has_content
                has_content = False
                if kept is None and matches():
                    kept = total
    except (OSError, ValueError, CapsuleEntryError):
        return None
    total += has_content  # an unterminated last line
    if kept is None or total <= kept:
        return None
    return kept, total - kept


def binding_first_divergence(
    binding: CapsuleBinding,
    capsule_dir: Path | None = None,
    *,
    signature_ok: bool = False,
) -> dict[str, Any] | None:
    """The first modified or missing evidence file, or None when every digest held.

    None also when the capsule was sealed before ``evidence_digests`` existed:
    nothing per-file was checked, so nothing can be named.

    With *capsule_dir* and a verified signature, an event stream that only had
    records appended also gets the ``index`` of the first one, plus
    ``appended_records`` (a key present only then).
    """
    if not binding.digests_present:
        return None
    reasons = dict.fromkeys(binding.mismatched, "modified")
    reasons.update(dict.fromkeys(binding.missing, "missing"))
    if not reasons:
        return None
    first = min(reasons, key=lambda rel: (rel not in EVENT_STREAM_FILES, rel))
    stream, event_type = EVENT_STREAM_FILES.get(first, (None, None))
    divergence: dict[str, Any] = {
        "path": first,
        "stream": stream,
        "event_type": event_type,
        "index": None,
        "reason": reasons[first],
        "granularity": GRANULARITY_FILE,
        "divergent_files": len(reasons),
    }
    sealed = dict(binding.sealed_digests).get(first)
    if signature_ok and capsule_dir is not None and event_type and sealed:
        found = _appended_records(capsule_dir, first, sealed)
        if found is not None:
            divergence["index"], divergence["appended_records"] = found
            divergence["granularity"] = GRANULARITY_RECORD
    return divergence


def format_binding_first_divergence(divergence: dict[str, Any]) -> list[str]:
    """Human lines naming the first divergent file, and the record or why not."""
    kind = divergence.get("event_type")
    what = f"{one_line(kind)} records" if kind else "evidence file"
    more = int(divergence.get("divergent_files") or 1) - 1
    also = f" ({more} more file(s) also diverge)" if more > 0 else ""
    if divergence.get("index") is None:
        detail = "record index not locatable: the seal holds one sha256 per file"
    else:
        detail = (
            f"first divergent record: index {one_line(divergence.get('index'))} "
            f"({one_line(kind)}), counted from 0 in this file; the bytes before it match "
            f"the sealed sha256, {one_line(divergence.get('appended_records'))} "
            "record(s) appended"
        )
    return [
        f"First divergence: {one_line(divergence.get('path'), PATH_LIMIT)} ({what}) "
        f"{one_line(divergence.get('reason'))} after sealing{also}",
        f"  {detail}",
    ]
