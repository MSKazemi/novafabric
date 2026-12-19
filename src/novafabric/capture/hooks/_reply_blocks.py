"""Reply blocks other than text and tool calls (thinking, server tool blocks, ...).

A model-call record holds the text and tool calls of a reply. By default every other block
is only named, by type and count, under :data:`CONTENT_BLOCKS_NOT_RECORDED_EXT`: nothing of
its content is stored. With :data:`REPLY_BLOCKS_ENV` set to ``1`` it is kept under
:data:`CONTENT_BLOCKS_EXT`, in reply order, as ``{"at", "block", "sha256"}``:

* ``at``: how many blocks of the served reply (the joined text, then each tool call)
  precede it;
* ``block``: the block as delivered. It is response content: capsule redaction and
  masking rewrite it like any other, and a content policy that withholds response text
  withholds the whole extension;
* ``sha256``: a digest of the block as delivered. A signature covers its block, so replay
  serves a block only while it still matches. No digest is written for a block a
  redaction rule matches -- it would commit to the secret -- and such a block is never
  served.

With the opt-in, a block that cannot be kept is still named by type and count only.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

#: Opt-in: ``1`` stores the content of the blocks. Read at call time.
REPLY_BLOCKS_ENV = "NOVAFABRIC_CAPTURE_REPLY_BLOCKS"
#: Reverse-DNS extension key: the kept blocks.
CONTENT_BLOCKS_EXT = "io.novafabric.content_blocks"
#: ``{block type: count}`` of reply blocks the record does not keep.
CONTENT_BLOCKS_NOT_RECORDED_EXT = "io.novafabric.content_blocks_not_recorded"
#: Most blocks kept for one reply.
MAX_KEPT_BLOCKS = 256
_MAX_BLOCK_TYPES = 16
#: Block types the record itself holds.
_RECORDED_TYPES = frozenset({"text", "tool_use"})

REFUSED_BY_RULE = "a redaction rule matches its content"
REFUSED_CHANGED = "its recorded content was changed after it was delivered"


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _canonical(block: dict[str, Any]) -> str:
    return json.dumps(block, sort_keys=True, separators=(",", ":"))


def _digest(block: dict[str, Any]) -> str:
    # Labelled, or the capsule's secret scanner reads 64 bare hex digits as a key.
    return "sha256:" + hashlib.sha256(_canonical(block).encode("ascii")).hexdigest()


def _as_json(block: Any) -> dict[str, Any] | None:
    """The delivered fields of an SDK model, attribute object or mapping as JSON
    data, or ``None`` when they are not JSON."""
    try:
        if isinstance(block, dict):
            fields: Any = block
        elif callable(getattr(block, "model_dump", None)):
            fields = block.model_dump(mode="json", exclude_unset=True)
        else:
            fields = vars(block)
        value: dict[str, Any] = json.loads(json.dumps(fields))
    except Exception:  # noqa: BLE001 -- not JSON: counted as not recorded
        return None
    return value


def _rule_matches(block: dict[str, Any]) -> bool:
    """True when the capsule's secret rules would rewrite any of *block*."""
    from novafabric.capture.secrets import (
        exempt_signature,
        redact_json_strings,
        redact_secrets_in_text,
    )

    block = exempt_signature(block)
    line = _canonical(block)
    return redact_json_strings(block) != block or redact_secrets_in_text(line) != line


def keep_reply_blocks(record: dict[str, Any], content: Any) -> None:
    """Note on *record* the blocks of *content* its text and tool calls do not hold.

    They are kept only with the :data:`REPLY_BLOCKS_ENV` opt-in, else counted.
    """
    if not isinstance(content, (list, tuple)):
        return
    opted_in = os.environ.get(REPLY_BLOCKS_ENV) == "1"
    kept: list[dict[str, Any]] = []
    lost: dict[str, int] = {}
    has_text = False
    tool_calls = 0
    for block in content:
        kind = _get(block, "type")
        if kind == "text":
            has_text = has_text or bool(_get(block, "text"))
        elif kind == "tool_use":
            name = _get(block, "name")
            tool_calls += int(isinstance(name, str) and bool(name))
        if not isinstance(kind, str) or kind in _RECORDED_TYPES:
            continue
        value = _as_json(block) if opted_in and len(kept) < MAX_KEPT_BLOCKS else None
        if value is None:
            if kind not in lost and len(lost) >= _MAX_BLOCK_TYPES:
                kind = "other"
            lost[kind] = lost.get(kind, 0) + 1
            continue
        entry: dict[str, Any] = {"at": int(has_text) + tool_calls, "block": value}
        if not _rule_matches(value):
            entry["sha256"] = _digest(value)
        kept.append(entry)
    if kept:
        record.setdefault("extensions", {})[CONTENT_BLOCKS_EXT] = kept
    if lost:
        record.setdefault("extensions", {})[CONTENT_BLOCKS_NOT_RECORDED_EXT] = lost


def served_reply_blocks(
    stored: dict[str, Any],
) -> tuple[list[tuple[int, dict[str, Any]]], list[tuple[str, str]]]:
    """``(blocks to serve as (at, block), refused as (type, reason))`` of a record."""
    extensions = stored.get("extensions")
    entries = extensions.get(CONTENT_BLOCKS_EXT) if isinstance(extensions, dict) else None
    served: list[tuple[int, dict[str, Any]]] = []
    refused: list[tuple[str, str]] = []
    for entry in entries if isinstance(entries, list) else []:
        block = _get(entry, "block")
        kind = _get(block, "type")
        if not isinstance(block, dict) or not isinstance(kind, str) or kind in _RECORDED_TYPES:
            continue
        digest = entry.get("sha256")
        at = entry.get("at")
        if not isinstance(digest, str):
            refused.append((kind, REFUSED_BY_RULE))
        elif digest != _digest(block):
            refused.append((kind, REFUSED_CHANGED))
        else:
            served.append((at if isinstance(at, int) and at >= 0 else 0, block))
    return served, refused
