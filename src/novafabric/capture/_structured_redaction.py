"""Keep a YAML or JSON file readable after the redaction rules have rewritten its text.

The rules run over a file's text. That is enough where a secret is part of a string. It is
not enough where the secret *is* the value: the marker starts with ``[``, so
``key: [REDACTED:x]`` is a list to YAML (and a parse error when text follows), a number
becomes invalid JSON, and ``drop`` turns a YAML string into null.

The repair fails closed by construction. It works on the *redacted* text and only adds
quotes to it (``''`` or ``""`` where ``drop`` left no value), so nothing the rules removed
can come back: no value is read from the original and redacted again. The original is
parsed only to tell which types the file had. Where quoting does not give those back, the
redacted text stands, even though the file no longer reads as it did.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any, NamedTuple

import yaml

from novafabric import _bounded_yaml
from novafabric.capture._redaction_limit import checkpoint

logger = logging.getLogger(__name__)

#: A document, or a ``.jsonl`` line, longer than this is not repaired: PyYAML takes about
#: a second for each 256 KiB it reads, and a repair reads a file several times.
MAX_REPAIR_CHARS = 128 * 1024

_MARKER = re.compile(r"\[REDACTED:[a-z0-9\-]{1,64}+(?::sha256:[0-9a-f]{8})?\]")

#: A string, a string that never ends, a bare word (a marker is part of one), or a
#: punctuation mark. The second is consumed whole so that no later quote scans it again.
_JSON_TOKEN = re.compile(
    rf'(?P<string>"(?:[^"\\]|\\.)*+")'
    r'|(?P<open>"(?:[^"\\]|\\[\s\S])*+\\?+)'
    rf'|(?P<bare>(?:{_MARKER.pattern}|[^\s"{{}}\[\]:,])++)'
    r"|(?P<punct>[{}\[\]:,])"
)
#: A YAML line that ends where a value belongs: ``key:`` or ``-``.
_LEFT_EMPTY = re.compile(r"(?::|^[ \t]*+(?:-[ \t]++(?=-))*+-)[ \t]*+(?=\r?$)")


def _with_inserted(text: str, inserts: list[tuple[int, str]]) -> str:
    """*text* with each string of *inserts* put in at its position. Nothing is removed."""
    pieces: list[str] = []
    done = 0
    for at, added in sorted(inserts, key=lambda insert: insert[0]):
        pieces += (text[done:at], added)
        done = at
    return "".join(pieces) + text[done:]


def _quote_json(original: str, redacted: str) -> str:
    """*redacted* with each bare word that holds a marker quoted, and ``""`` for no value."""
    inserts: list[tuple[int, str]] = []
    previous = ""
    for token in _JSON_TOKEN.finditer(redacted):
        mark = token.group()
        if token["bare"] and _MARKER.search(mark):
            inserts += ((token.start(), '"'), (token.end(), '"'))
        elif token["punct"] and previous + mark in (":,", ":}", "[,", ",,", ",]"):
            inserts.append((token.start(), '""'))
        previous = mark if token["punct"] else ""
    return _with_inserted(redacted, inserts)


def _fill_empty_values(original: str, redacted: str) -> str:
    """*redacted* with ``''`` at the end of each line that lost its value."""
    lines = original.split("\n")
    new_lines = redacted.split("\n")
    if len(lines) != len(new_lines):
        return redacted
    for at, (old, new) in enumerate(zip(lines, new_lines, strict=True)):
        if old != new and not _LEFT_EMPTY.search(old) and (end := _LEFT_EMPTY.search(new)):
            gap = "" if new[: end.end()].endswith((" ", "\t")) else " "
            new_lines[at] = new[: end.end()] + gap + "''" + new[end.end() :]
    return "\n".join(new_lines)


def _quote_yaml(original: str, redacted: str) -> str:
    """*redacted* with each unquoted scalar that starts with a marker quoted."""
    text = _fill_empty_values(original, redacted)
    markers = {m.start() for m in _MARKER.finditer(text)}
    if not markers:
        return text
    # Read with each marker as a plain word of its length, so positions are those of text.
    loader = _bounded_yaml.BoundedSafeLoader(_MARKER.sub(lambda m: "x" * len(m[0]), text))
    try:
        root = loader.get_single_node()
    finally:
        loader.dispose()
    inserts: list[tuple[int, str]] = []
    pending = [root]
    seen: set[int] = set()
    while pending:
        node = pending.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            pending += [part for pair in node.value for part in pair]
        elif isinstance(node, yaml.SequenceNode):
            pending += node.value
        elif node.style is None and node.start_mark.index in markers:
            start, end = node.start_mark.index, node.end_mark.index
            inserts += ((start, "'"), (end, "'"))
            # A quote inside a single-quoted scalar is written twice.
            inserts += [(at, "'") for at in range(start, end) if text[at] == "'"]
    return _with_inserted(text, inserts)


class _Format(NamedTuple):
    load: Callable[[str], Any]
    #: ``quote(original, redacted)``: *redacted* with only quotes added.
    quote: Callable[[str, str], str]


_JSON = _Format(json.loads, _quote_json)
_YAML = _Format(_bounded_yaml.safe_load, _quote_yaml)


def _format_of(name: str) -> _Format | None:
    if name.endswith(".json"):
        return _JSON
    if name.endswith((".yaml", ".yml")) or name == "env.lock":
        return _YAML
    return None


def _same_types(before: Any, after: Any) -> bool:
    """Whether *after* reads as *before* did: the same containers, and each value either
    of the same type or a masked string.
    """
    if isinstance(before, dict):
        return (
            isinstance(after, dict)
            and len(before) == len(after)
            and all(
                _same_types(k1, k2) and _same_types(v1, v2)
                for (k1, v1), (k2, v2) in zip(before.items(), after.items(), strict=True)
            )
        )
    if isinstance(before, list):
        return (
            isinstance(after, list)
            and len(before) == len(after)
            and all(map(_same_types, before, after))
        )
    if type(before) is type(after):
        return True
    # A masked number or date is a string.
    return isinstance(after, str) and (not after or _MARKER.search(after) is not None)


def _repaired(form: _Format, original: str, redacted: str, name: str) -> str:
    """*redacted*, quoted where that is what it takes to read as *original* did.

    Every exception is caught: the parsers read workload files and raise more than their
    own error types (``OverflowError`` for an escape past the last code point), and an
    escape from here would leave this file and the ones not yet scanned unmasked.
    """
    if max(len(original), len(redacted)) > MAX_REPAIR_CHARS:
        return redacted
    try:
        before = form.load(original)
    except Exception:  # noqa: BLE001
        return redacted  # not readable before redaction either
    try:
        if _same_types(before, form.load(redacted)):
            return redacted
    except Exception:  # noqa: BLE001, S110
        # The redacted text no longer parses: the repair below is tried next.
        pass
    try:
        quoted = form.quote(original, redacted)
        if _same_types(before, form.load(quoted)):
            return quoted
    except Exception:  # noqa: BLE001, S110
        # Quoting did not help either: the warning below reports the file.
        pass
    logger.warning(
        "novafabric.secrets: %s does not parse as before after redaction", name
    )
    return redacted


def keep_structure(name: str, original: str, redacted: str) -> str:
    """The text to write for capsule file *name*, given its text before and after the rules.

    The result is *redacted*, or *redacted* with quotes added. It is *redacted* unchanged
    when that already reads with the same types, when *name* is not a YAML or JSON file,
    when *original* did not parse, and when quoting is not enough.
    """
    if redacted == original:
        return redacted
    if not name.endswith(".jsonl"):
        form = _format_of(name)
        return redacted if form is None else _repaired(form, original, redacted, name)
    lines = original.split("\n")
    new_lines = redacted.split("\n")
    if len(new_lines) != len(lines):  # a rule read across lines: no line has its pair
        return redacted
    repaired: list[str] = []
    for old, new in zip(lines, new_lines, strict=True):
        checkpoint()
        repaired.append(new if new == old else _repaired(_JSON, old, new, name))
    return "\n".join(repaired)
