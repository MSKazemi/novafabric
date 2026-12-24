"""Content a run's content policy withheld outside the model and tool calls.

``nova diff`` does not compare an adapter's own streams or the run's error message. When
one side withheld them it says so: "no differences" would otherwise read as "the same
content". Equal digests of one kind (keyed under one key, or the plain ones a run without a
content policy keeps below ``forensic``) do establish that, and are not reported.
"""

from __future__ import annotations

from typing import Any

from novafabric.capture._content_projection import NOT_RECORDED_TEXT, WITHHELD_TEXT
from novafabric.capture._tool_codec import CONTENT_EXT

#: The streams an adapter writes through its run's content policy.
ADAPTER_STREAMS = ("a2a-tasks.jsonl", "bedrock-traces.jsonl")

#: Why two records' content digests cannot be compared.
NOT_COMPARABLE_OTHER_KEY = "digest from another installation"
NOT_COMPARABLE_UNAVAILABLE = "digest unavailable"
NOT_COMPARABLE_ONE_SIDE = "content digests on one side only"
NOT_COMPARABLE_DIFFERENT = "digests differ"

Records = list[dict[str, Any]]


def _block(record: dict[str, Any]) -> dict[str, Any] | None:
    """The content block of an entry whose content was withheld, else ``None``."""
    extensions = record.get("extensions")
    block = extensions.get(CONTENT_EXT) if isinstance(extensions, dict) else None
    if isinstance(block, dict) and block.get("content_stored") is False:
        return block
    return None


def _digests(block: dict[str, Any]) -> dict[str, Any] | None:
    """``field -> digest`` of every withheld field, or ``None`` when one has no digest.

    The list of names is cut, so all the digests are read: a block with more fields than
    names is compared in full, or not at all when it says there are more than it holds.
    """
    withheld = block.get("withheld")
    if "omitted" in block or not isinstance(withheld, list):
        return None
    found = {name: value for name, value in block.items() if name.endswith("_digest")}
    if not all(isinstance(value, str) and value for value in found.values()):
        return None
    if not all(isinstance(name, str) and f"{name}_digest" in found for name in withheld):
        return None
    return found if len(found) == block.get("withheld_total", len(found)) else None


def _stores_content(record: dict[str, Any]) -> bool:
    return "input" in record or "result" in record or record.get("trace_type") in record


def _plain_digests(record: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in record.items() if k == "digest" or k.endswith("_digest")}


def _plain_not_compared(a: Records, b: Records, skipped: int) -> str | None:
    """:func:`stream_not_compared` for entries without a content block: below ``forensic``
    they hold a digest instead of the content. Stored content is not looked at."""
    stored = [_stores_content(record) for record in (*a, *b)]
    if all(stored):
        return None
    if any(stored) or not a or not b:
        return NOT_COMPARABLE_ONE_SIDE
    digests = [_plain_digests(record) for record in (*a, *b)]
    #: ``None`` for a digest that is not keyed.
    keys = {record.get("digest_key_id") for record in (*a, *b)}
    if skipped or not all(digests) or (None in keys and len(keys) > 1):
        return NOT_COMPARABLE_UNAVAILABLE
    if len(keys) > 1:
        return NOT_COMPARABLE_OTHER_KEY
    return None if digests[: len(a)] == digests[len(a) :] else NOT_COMPARABLE_DIFFERENT


def stream_not_compared(a: Records, b: Records, skipped: int = 0) -> str | None:
    """Why withheld content of a stream's two sides is not shown to be equal, else ``None``.

    *skipped* lines could not be read, on either side.
    """
    blocks_a, blocks_b = [_block(r) for r in a], [_block(r) for r in b]
    if not any((*blocks_a, *blocks_b)):
        return _plain_not_compared(a, b, skipped)
    withheld = [block for block in (*blocks_a, *blocks_b) if block is not None]
    if len(withheld) != len(a) + len(b) or not a or not b:
        return NOT_COMPARABLE_ONE_SIDE
    digests = [_digests(block) for block in withheld]
    keys = {(block.get("key_id"), block.get("version")) for block in withheld}
    if skipped or None in digests or any(not isinstance(key, str) for key, _version in keys):
        return NOT_COMPARABLE_UNAVAILABLE
    if len(keys) > 1:
        return NOT_COMPARABLE_OTHER_KEY
    return None if digests[: len(a)] == digests[len(a) :] else NOT_COMPARABLE_DIFFERENT


def error_not_compared(manifest_a: dict[str, Any], manifest_b: dict[str, Any]) -> bool:
    """Whether both runs failed and a message that was not kept leaves open if they failed
    alike."""
    errors = [manifest_a.get("error"), manifest_b.get("error")]
    messages = [e.get("message") for e in errors if isinstance(e, dict)]
    return len(messages) == 2 and any(
        text in messages for text in (WITHHELD_TEXT, NOT_RECORDED_TEXT)
    )
