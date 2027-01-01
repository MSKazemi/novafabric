"""What is not recorded of a streamed reply that broke, or that the caller stopped early.

Such a reply can end in the start of a secret, which no redaction rule matches. Its
unfinished choices are redacted first and then lose an unfinished last word. Only that
word: a partial reply is usually short, and the tail the size cap leaves out
(``CUT_TAIL_CHARS``) would empty it.
"""

from __future__ import annotations

import re
from typing import Any

from novafabric.capture.hooks._reply_blocks import CONTENT_BLOCKS_EXT
from novafabric.capture.hooks._tool_call_refs import OTHER_TOOL_CALLS_EXT
from novafabric.capture.secrets import redact_secrets_in_text

# Named by value: the modules that define these import the one that imports this.
_REFUSAL_EXT = "io.novafabric.refusal"
_OLLAMA_THINKING_EXT = "io.novafabric.ollama.thinking"
_BEDROCK_BLOCKS_EXT = "io.novafabric.bedrock.blocks"

#: A word this short gives nothing of a secret away.
_HARMLESS_CHARS = 3
#: A longer run of letters is not taken for a word.
_WORD_CHARS = 24
#: Letters as prose writes them, with the punctuation around them. A cut token mixes
#: cases, digits and signs, and so does not match.
_ORDINARY_WORD = re.compile(
    r"""[("'\[*`]*(?:[A-Z]?[a-z]+|[A-Z]+)(?:['-][a-z]+)*-?[)"'\]*`.,;:!?]*"""
)
#: Before the last word, these say that even an ordinary one may be a secret's start.
_SECRET_NAME = re.compile(
    r"(?i)password|passwd|passphrase|pwd|secret|token|api[_ -]?key|access[_ -]?key"
    r"|authorization|bearer|cookie|credential"
)
_NAME_REACH = 40
#: Keys of a kept reply block that hold reply text.
_BLOCK_TEXT_KEYS = frozenset({"text", "thinking", "input", "_unparsed"})


def _last_word_start(text: str, max_chars: int) -> int:
    """Where the last word of *text* starts, looking back at most *max_chars*. A word is
    a run of printable ASCII without a space; ``len(text)`` when it ends in none."""
    start, floor = len(text), max(0, len(text) - max_chars)
    while start > floor and "!" <= text[start - 1] <= "~":
        start -= 1
    return start


def finished_part(text: str, max_chars: int) -> str:
    """*text* as recorded: unchanged, or redacted and without its unfinished last word
    (at most *max_chars* of it)."""
    start = _last_word_start(text, max_chars)
    word = text[start:]
    if len(word) <= _HARMLESS_CHARS:
        return text
    if (len(word) <= _WORD_CHARS and _ORDINARY_WORD.fullmatch(word)
            and not _SECRET_NAME.search(text[max(0, start - _NAME_REACH):start])):
        return text
    # Redacted first, so that the cut splits no match of a rule.
    redacted = redact_secrets_in_text(text)
    return redacted[:_last_word_start(redacted, max_chars)]


class _Trim:
    def __init__(self, max_chars: int) -> None:
        self.max_chars = max_chars
        self.changed = False

    def text(self, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        kept = finished_part(value, self.max_chars)
        self.changed = self.changed or kept != value
        return kept

    def arguments(self, holder: Any, key: str) -> None:
        """Tool arguments: text, or an unparsed text. Parsed ones arrived whole."""
        value = holder.get(key)
        if isinstance(value, dict) and "_unparsed" in value:
            value["_unparsed"] = self.text(value["_unparsed"])
        elif isinstance(value, str):
            holder[key] = self.text(value)

    def block(self, value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            return {k: self.block(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [self.block(v, key) for v in value]
        return self.text(value) if key in _BLOCK_TEXT_KEYS else value


def _choice(trim: _Trim, choice: dict[str, Any]) -> None:
    message = choice.get("message")
    if not isinstance(message, dict):
        return
    message["content"] = trim.text(message.get("content"))
    for call in message.get("tool_calls") or []:
        if isinstance(call, dict):
            trim.arguments(call, "arguments")
    if isinstance(message.get("function_call"), dict):
        trim.arguments(message["function_call"], "arguments")


def _extensions(trim: _Trim, extensions: dict[str, Any], open_indexes: set[Any]) -> None:
    for pair in extensions.get(_REFUSAL_EXT) or []:
        if pair[0] in open_indexes:
            pair[1] = trim.text(pair[1])
    for index, call in extensions.get(OTHER_TOOL_CALLS_EXT) or []:
        if index in open_indexes:
            trim.arguments(call, "arguments")
            trim.arguments(call, "input")
    if _OLLAMA_THINKING_EXT in extensions:
        extensions[_OLLAMA_THINKING_EXT] = trim.text(extensions[_OLLAMA_THINKING_EXT])
    for entry in extensions.get(CONTENT_BLOCKS_EXT) or []:
        before = entry["block"]
        entry["block"] = trim.block(before)
        if entry["block"] != before:
            entry.pop("sha256", None)  # a changed block is not served


def _bedrock_layout(trim: _Trim, layout: list[Any], content: Any) -> None:
    """The block layout slices the recorded text, so its lengths follow the text."""
    texts = [e for e in layout if e.get("type") == "text"]
    left = len(content) if isinstance(content, str) else 0
    for number, entry in enumerate(texts):
        entry["chars"] = left if number == len(texts) - 1 else min(entry["chars"], left)
        left -= entry["chars"]
    for entry in layout:
        if entry.get("type") == "toolUse" and "input" in entry:
            entry["input"] = trim.text(entry["input"])
        if isinstance(entry.get("block"), dict):
            entry["block"] = trim.block(entry["block"])


def trim_broken_reply(record: dict[str, Any], *, max_chars: int) -> bool:
    """Trim (in place) every choice of *record* the provider did not finish. True when
    something was left out. Call it for a reply whose stream did not run to its end."""
    open_choices = [
        c for c in record.get("gen_ai.response.choices") or []
        if isinstance(c, dict) and not c.get("finish_reason")
    ]
    if not open_choices:
        return False
    trim = _Trim(max_chars)
    for choice in open_choices:
        _choice(trim, choice)
    extensions = record.get("extensions")
    if isinstance(extensions, dict):
        _extensions(trim, extensions, {c.get("index", 0) for c in open_choices})
        layout = extensions.get(_BEDROCK_BLOCKS_EXT)
        if isinstance(layout, list):
            message = open_choices[0].get("message") or {}
            _bedrock_layout(trim, layout, message.get("content"))
    return trim.changed
