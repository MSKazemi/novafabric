"""Say when text a person typed into stored evidence looks like it holds a credential.

An asset spec, a hold reason, an approval note and an annotation note are kept as
written: digests and records cover the author's own words, so masking them in silence
would change what was attested. The author is told instead. The warning names the field
and the rule that matched, never the value.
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

_MAX_NAME = 80  # characters of one key in a field name
_MAX_FIELDS = 10  # fields named in one warning

# A bare SHA-256 has the shape of a hex key; a field named as a digest says which it is.
_DIGEST_FIELD = re.compile(r"sha-?_?256|digest|hash|checksum", re.IGNORECASE)
_HEX_256 = re.compile(r"[0-9a-f]{64}")


def log_warning(message: str) -> None:
    """The default :data:`Warn`: a WARNING log record."""
    logger.warning("%s", message)


def _name(key: str) -> str:
    """*key* as it may be printed: a key can itself hold a credential or control characters."""
    if scan_text_rule_ids(key):
        return "(a key that is itself a match)"
    shown = key if key.isprintable() else ascii(key)
    return shown if len(shown) <= _MAX_NAME else shown[:_MAX_NAME] + "..."


def _matches(value: Any, field: str, key: str) -> Iterator[tuple[str, list[str]]]:
    if isinstance(value, str):
        if _DIGEST_FIELD.search(key) and _HEX_256.fullmatch(value):
            return
        # Some rules need the key's name next to the value (`aws_secret_access_key=...`).
        found = scan_text_rule_ids(value) or scan_text_rule_ids(f"{key}={value}")
        if found:
            yield field, found
    elif isinstance(value, Mapping):
        for raw, item in value.items():
            inner = str(raw)
            shown = _name(inner)
            path = f"{field}.{shown}" if field else shown
            if in_key := scan_text_rule_ids(inner):
                yield path, in_key
            yield from _matches(item, path, inner)
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _matches(item, f"{field}[{index}]", key)


def credential_warning(fields: Mapping[str, Any], *, kept_in: str) -> str | None:
    """The warning for *fields* (name to text, or nested JSON), or ``None`` when clean.

    *kept_in* says where the text ends up, for example ``"the hold ledger"``.
    """
    matched: dict[str, None] = {}
    unchecked: dict[str, None] = {}
    for field, rules in _matches(fields, "", ""):
        kinds = [rule for rule in rules if rule != _SCAN_LIMIT_ID]
        if kinds:
            matched[f"{field} ({', '.join(kinds)})"] = None
        else:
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
    return "; ".join(parts) or None


def _listed(fields: Mapping[str, None]) -> str:
    names = list(fields)
    more = len(names) - _MAX_FIELDS
    return ", ".join(names[:_MAX_FIELDS]) + (f" and {more} more" if more > 0 else "")
