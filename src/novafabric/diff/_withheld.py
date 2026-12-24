"""Content a run's content policy withheld outside the model and tool calls.

``nova diff`` does not compare an adapter's own streams or the run's error message. When
one side withheld them it says so: "no differences" would otherwise read as "the same
content". Equal keyed digests under one key do establish that, and are not reported.
"""

from __future__ import annotations

from typing import Any

from novafabric.capture._content_projection import WITHHELD_TEXT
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


def _digests(block: dict[str, Any]) -> dict[str, str] | None:
    """``field -> digest`` of every withheld field, or ``None`` when one has no digest."""
    withheld = block.get("withheld")
    if "omitted" in block or not isinstance(withheld, list):
        return None
    found = {name: block.get(f"{name}_digest") for name in withheld if isinstance(name, str)}
    if len(found) != len(withheld):
        return None
    usable = {name: value for name, value in found.items() if isinstance(value, str) and value}
    return usable if len(usable) == len(found) else None


def stream_not_compared(a: Records, b: Records, skipped: int = 0) -> str | None:
    """Why withheld content of a stream's two sides is not shown to be equal, else ``None``.

    *skipped* lines could not be read, on either side.
    """
    blocks_a, blocks_b = [_block(r) for r in a], [_block(r) for r in b]
    if not any((*blocks_a, *blocks_b)):
        return None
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
    """Whether both runs failed and a withheld message leaves open if they failed alike."""
    errors = [manifest_a.get("error"), manifest_b.get("error")]
    messages = [e.get("message") for e in errors if isinstance(e, dict)]
    return len(messages) == 2 and WITHHELD_TEXT in messages
