"""A signature of a streamed response body's bytes that holds none of its content.

A folded record keeps the strings of an Ollama NDJSON stream or a Bedrock event
stream, not the bytes they arrived in. Capture signs the bytes so mocked replay can
say whether it served the same ones, under :data:`STREAM_BODY_EXT`:

* ``style``: how every JSON line or frame payload was written (:data:`JSON_STYLES`);
* ``sha256``: a ``sha256:`` digest over each frame's headers and its *skeleton* -- the payload
  with every content string replaced by its length and every other unlisted number
  by a mark.

A frame counts only when its payload is exactly its parsed value written in that
style. Equal signatures therefore mean equal layout and, with the content values
served from the record, equal bytes; the values themselves are not compared here.
A payload no style rebuilds leaves the stream unsigned: not compared.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from novafabric.capture.hooks._aws_eventstream import Decoder, Message

STREAM_BODY_EXT = "io.novafabric.stream_body"
#: Bedrock's anti-side-channel padding field on stream event payloads: random
#: characters, neither recorded nor signed.
PADDING_FIELD = "p"

#: Style name to ``json.dumps`` separators, ``ensure_ascii`` and whether ``<``,
#: ``>``, ``&`` and the two Unicode line separators are escaped, as Go writes them.
JSON_STYLES: dict[str, tuple[tuple[str, str], bool, bool]] = {
    "compact": ((",", ":"), False, False),
    "compact-ascii": ((",", ":"), True, False),
    "spaced": ((", ", ": "), True, False),
    "spaced-utf8": ((", ", ": "), False, False),
    "go": ((",", ":"), False, True),
}
_GO_ESCAPED = ("<", ">", "&", "\u2028", "\u2029")

#: Fields the skeleton keeps verbatim: protocol names, timings and counts the record
#: already holds in the clear. Everything else is content until shown otherwise.
_KEPT_STRINGS = frozenset({
    "model", "created_at", "done_reason", "role", "name", "stopReason", "toolUseId",
})
_KEPT_NUMBERS = frozenset({
    "total_duration", "load_duration", "prompt_eval_count", "prompt_eval_duration",
    "eval_count", "eval_duration", "contentBlockIndex", "index", "inputTokens",
    "outputTokens", "totalTokens", "latencyMs",
})


def encode_json(value: Any, style: str) -> bytes:
    """*value* written as :data:`JSON_STYLES` *style* writes it."""
    separators, ensure_ascii, go = JSON_STYLES[style]
    text = json.dumps(value, separators=separators, ensure_ascii=ensure_ascii)
    if go:
        for char in _GO_ESCAPED:  # only ever inside a JSON string
            text = text.replace(char, f"\\u{ord(char):04x}")
    return text.encode("utf-8")


def _skeleton(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: _skeleton(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_skeleton(v) for v in value]
    if isinstance(value, str):
        return value if key in _KEPT_STRINGS else ["s", len(value)]
    if value is None or isinstance(value, bool) or key in _KEPT_NUMBERS:
        return value
    return "n"


class BodySignature:
    """Signs a body frame by frame in constant memory beyond the unfinished line."""

    def __init__(self) -> None:
        self._sha = hashlib.sha256()
        self._styles = list(JSON_STYLES)
        self._failed = False
        self._line = bytearray()

    def frame(self, head: str, payload: bytes, *, padding: str | None = None) -> None:
        """One NDJSON line (*head*: its terminator) or event frame (its headers); the
        *padding* field takes part in the style check but not in the digest."""
        if self._failed:
            return
        try:
            value = json.loads(payload)
            self._styles = [s for s in self._styles if encode_json(value, s) == payload]
            if padding is not None and isinstance(value, dict):
                value = {k: v for k, v in value.items() if k != padding}
            signed = json.dumps([head, _skeleton(value)]).encode("utf-8")
        except (ValueError, RecursionError):
            self._failed = True
            return
        if not self._styles:
            self._failed = True
            return
        self._sha.update(len(signed).to_bytes(8, "big") + signed)

    def feed_lines(self, data: bytes) -> None:
        """NDJSON bytes, in any pieces."""
        if self._failed:
            return
        self._line.extend(data)
        *lines, rest = bytes(self._line).split(b"\n")
        self._line = bytearray(rest)
        for line in lines:
            self.frame("\n", line)

    def message(self, message: Message) -> None:
        """One decoded event-stream frame."""
        headers = [[name, value if isinstance(value, str) else repr(value)]
                   for name, value in message.headers.items()]
        self.frame(json.dumps(headers), message.payload, padding=PADDING_FIELD)

    def value(self) -> dict[str, str] | None:
        """The signature, or ``None`` when some frame cannot be rebuilt. Ends the body."""
        if self._line:
            self.frame("", bytes(self._line))
            self._line.clear()
        if self._failed:
            return None
        # Labelled, or the capsule's secret scanner reads 64 bare hex digits as a key.
        return {"style": self._styles[0], "sha256": f"sha256:{self._sha.hexdigest()}"}


def ndjson_signature(body: bytes) -> dict[str, str] | None:
    signature = BodySignature()
    signature.feed_lines(body)
    return signature.value()


def eventstream_signature(body: bytes) -> dict[str, str] | None:
    signature = BodySignature()
    decoder = Decoder()
    for message in decoder.feed(body):
        signature.message(message)
    if decoder.failed is not None or decoder.pending:
        return None
    return signature.value()
