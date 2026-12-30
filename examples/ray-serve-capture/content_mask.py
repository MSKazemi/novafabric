"""Keep no request or response text in the client's capsule (experimental).

    PYTHONPATH=examples/ray-serve-capture \\
        nova capture --masker content_mask:MaskContent -- python client.py

A project masker (``nova capture --masker``): it replaces the message contents and the recorded
response body of each model call with a marker. Roles, model names, status, timing, headers and
the digest of the request stay. The client's capsule can then not be used for a mocked replay.
"""
from __future__ import annotations

import re

from novafabric.masking import UNCHANGED, MaskContext, MaskField

MARKER = "[MASKED:content]"
#: The fields of a ``model-calls.jsonl`` line that carry what was sent or answered.
_CONTENT = re.compile(
    r"^model-calls\.jsonl#L\d+ ("
    r"gen_ai\.request\.messages\[\d+\]\.(?!role$)"
    r"|gen_ai\.response\.choices\[\d+\]\.(?!finish_reason$|message\.role$)"
    r"|extensions\.io\.novafabric\.wire\.response\.chunks\["
    r")"
)


class MaskContent:
    masker_id = "example-ray-serve-content"
    masker_version = "1"
    pattern_ids = ("model-call-content",)

    def mask(self, field: MaskField, value: str, context: MaskContext) -> str | object:
        return MARKER if _CONTENT.match(field.target_ref) else UNCHANGED
