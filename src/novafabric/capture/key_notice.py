"""Say when text a person typed into stored evidence looks like it holds a credential.

An asset spec, a hold reason, an approval note and an annotation note are kept as
written: digests and records cover the author's own words, so masking them in silence
would change what was attested. The author is told instead. The warning names the field
and the rule that matched, never the value.

A server route waits for the answer, so at most :data:`MAX_CHECKED_CHARS` characters are
looked at. When there was more, the warning says what was not checked.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from novafabric.capture.secrets import _SCAN_LIMIT_ID, scan_text_rule_ids

logger = logging.getLogger(__name__)

#: Receives one warning. The CLI prints it, a server route returns it.
Warn = Callable[[str], None]

#: Characters of one stored record that are checked. The slowest text found needed about
#: nine seconds for a million, and nothing else is served meanwhile.
MAX_CHECKED_CHARS = 65_536
_TEXT_COST = 16  # what looking at one more short text costs, in characters

_MAX_NAME = 80  # characters of one key in a field name
_MAX_FIELDS = 10  # fields named in one warning

# A bare SHA-256 has the shape of a hex key; a field named as a digest says which it is.
_DIGEST_FIELD = re.compile(r"sha-?_?256|digest|hash|checksum", re.IGNORECASE)
_HEX_256 = re.compile(r"[0-9a-f]{64}")


def log_warning(message: str) -> None:
    """The default :data:`Warn`: a WARNING log record."""
    logger.warning("%s", message)


class _Check:
    """Runs the rules on text until :data:`MAX_CHECKED_CHARS` characters were looked at."""

    def __init__(self) -> None:
        self._left = MAX_CHECKED_CHARS
        self.stopped = False  # there was more text than that

    def rules(self, key: str, value: str | None = None) -> list[str]:
        """The rules that match *key*, or its *value*, alone or named by the key.

        Nothing is said about what is behind the limit: ask :attr:`stopped`.
        """
        text = key if value is None else value
        if len(text) + _TEXT_COST > self._left:
            self.stopped = True
            text = text[: max(self._left - _TEXT_COST, 0)]
        self._left -= len(text) + _TEXT_COST
        found = scan_text_rule_ids(text)
        if value is None:
            return found
        # Some rules need the key's name next to the value (`aws_secret_access_key=...`).
        return found or scan_text_rule_ids(f"{key[-_MAX_NAME:]}={text}")


def _name(key: str, rules: list[str]) -> str:
    """*key* as it may be printed: a key can itself hold a credential or control characters."""
    if rules:
        return "(a key that is itself a match)"
    shown = key if key.isprintable() else ascii(key)
    return shown if len(shown) <= _MAX_NAME else shown[:_MAX_NAME] + "..."


def _matches(
    value: Any, field: str, key: str, check: _Check
) -> Iterator[tuple[str, list[str]]]:
    """``(field, rules)`` of each match. Once *check* stopped, the last field is the one it
    stopped in, and nothing after it was looked at."""
    if isinstance(value, str):
        if _HEX_256.fullmatch(value) and _DIGEST_FIELD.search(key):
            return
        found = check.rules(key, value)
        if found or check.stopped:
            yield field, found
    elif isinstance(value, Mapping):
        for raw, item in value.items():
            inner = str(raw)
            in_key = check.rules(inner)
            shown = "(a key not checked in full)" if check.stopped else _name(inner, in_key)
            path = f"{field}.{shown}" if field else shown
            if in_key or check.stopped:
                yield path, in_key
            if check.stopped:
                return
            yield from _matches(item, path, inner, check)
            if check.stopped:
                return
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _matches(item, f"{field}[{index}]", key, check)
            if check.stopped:
                return


def credential_warning(fields: Mapping[str, Any], *, kept_in: str) -> str | None:
    """The warning for *fields* (name to text, or nested JSON), or ``None`` when clean.

    *kept_in* says where the text ends up, for example ``"the hold ledger"``. ``None``
    means that all of the text was checked: a longer one gets a warning that says so.
    """
    check = _Check()
    last = ""
    matched: dict[str, None] = {}
    unchecked: dict[str, None] = {}
    for field, rules in _matches(fields, "", "", check):
        last = field
        kinds = [rule for rule in rules if rule != _SCAN_LIMIT_ID]
        if kinds:
            matched[f"{field} ({', '.join(kinds)})"] = None
        elif rules:
            unchecked[field] = None
    parts = []
    if matched:
        parts.append(
            f"what looks like a credential is in: {_listed(matched)}. It is stored as "
            f"written, not masked: {kept_in} will hold it. If it is real, replace the "
            "credential"
        )
    if unchecked:
        parts.append(f"too long to check in full for credentials: {_listed(unchecked)}")
    if check.stopped:
        parts.append(
            f"the text is too long to check in full for credentials: the check stopped in "
            f"{last}, at its limit of {MAX_CHECKED_CHARS:,} characters, and nothing after that "
            "point was checked"
        )
    return "; ".join(parts) or None


def _listed(fields: Mapping[str, None]) -> str:
    names = list(fields)
    more = len(names) - _MAX_FIELDS
    return ", ".join(names[:_MAX_FIELDS]) + (f" and {more} more" if more > 0 else "")
