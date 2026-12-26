# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Text that a user wrote, as a role below ``admin`` gets it.

A saved view or a session holds free text: a description, a role, a query, metadata.
Before a role below ``admin`` sees it, what the rules recognise as a credential, an
e-mail address or an absolute path is taken out. The rules know shapes, not meanings:
private text in any other shape passes.

The rules read a text as a person does: an invisible character (a zero-width space, a
bidi control) does not take an address, a credential or a path out of their sight. They
run over a copy without such characters. What they find there is taken out, and every
word they leave alone is shown as it was written, joiners and all.

What is stored is never changed, and ``admin`` gets it as it is.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, Final

from novafabric.serve.shown_paths import shown_path, shown_record
from novafabric.support_bundle._redact import (
    DENY_KEY_PATTERN,
    REDACTED,
    mask_as_read,
    redact_line,
    without_unseen,
)

__all__ = ["ADDRESS_WITHHELD", "MAX_CHECKED_CHARS", "Position", "clean_record", "clean_text"]

#: A place in a record: the keys that lead to it, with ``"*"`` for an item of a list.
Position = tuple[str, ...]

ADDRESS_WITHHELD: Final = "[MASKED:email]"
#: A longer text is not searched, so it is not shown.
MAX_CHECKED_CHARS: Final = 16 * 1024

#: Maps a user wrote: in them a key that names a secret hides its value.
_USER_MAPS: Final = frozenset({"metadata", "query"})

# The look-behinds let a match start only at the start of a run, so a long run without
# an "@" is read once and not once from each of its characters.
_ADDRESS: Final = re.compile(
    r"(?<![\w.%+-])(?<![\w.%+-]')"
    r"[\w.%+-]+(?:'[\w.%+-]+)*(?:@|%40)"
    r"(?:\[[0-9A-Fa-f:.]{2,45}\]"
    r"|(?:\d{1,3}\.){3}\d{1,3}"
    r"|(?:[\w-]+\.)+(?:xn--[A-Za-z0-9-]+|[^\W\d_]{2,}))"
)
#: ``C:\...`` or ``\\server\...``, with the backslashes doubled or not. A directory may
#: hold spaces; the last name ends at the first one.
_WINDOWS_PATH: Final = re.compile(
    r"(?<![\w\\])(?:[A-Za-z]:\\+|\\\\+[^\\\s'\"]+\\+)"
    r"(?:[^\\\r\n:'\"<>|]+\\+)*"
    r"([^\\\s'\"<>|]*)"
)
#: An option written against its path, as a compiler takes ``-I/usr/include``.
_FLAG_PATH: Final = re.compile(
    r"(?<![\w./~-])(-{1,2}[A-Za-z][A-Za-z0-9_-]{0,30}?)(/(?!/)[^\s'\"`,;:()\[\]<>|]+)"
)
#: As ``shown_paths`` keeps them: routes of this server, not files.
_ROUTE_PREFIXES: Final = ("/api/", "/v0/", "/v1/")


def _is_one_path(text: str) -> bool:
    """True for a text that is a path and nothing else, so it may hold spaces.

    Prose can start with "/" too. There a space comes before the second "/", or
    there is no second one.
    """
    if not os.path.isabs(text) or "\n" in text or " /" in text:
        return False
    first, separator, _ = text[1:].partition("/")
    return bool(separator) and not any(c.isspace() for c in first) and not text.startswith(
        _ROUTE_PREFIXES
    )


def clean_text(text: str) -> str:
    """*text* without the credentials, addresses and paths that the rules recognise."""
    if len(text) > MAX_CHECKED_CHARS:
        return f"[withheld: over {MAX_CHECKED_CHARS} characters]"
    return mask_as_read(text, _without_shapes)


def _without_shapes(text: str) -> str:
    """*text* without what the rules recognise in it, read as it stands."""
    text = redact_line(text)
    text = _WINDOWS_PATH.sub(lambda m: m[1] or "[path]", text)
    if _is_one_path(text):
        text = shown_path(text, full=False)
    text = _FLAG_PATH.sub(lambda m: m[1] + shown_path(m[2], full=False), text)
    return _ADDRESS.sub(ADDRESS_WITHHELD, str(shown_record(text, full=False)))


def clean_record(
    record: Any,
    *,
    at: Mapping[Position, Callable[[str], str]] | None = None,
    check: Callable[[], None] | None = None,
    maps: frozenset[str] = frozenset(),
) -> Any:
    """*record* with every string and key as :func:`clean_text` gives it.

    Free text can be anywhere in it, so everything is looked at, not a list of fields.
    *at* names the places of the record that are treated otherwise, by their whole
    position: a key of a user's map that is called like a field of the record is not
    that field. *check* is called before each text and may raise to stop. *maps* names
    further keys that hold what somebody wrote, as ``metadata`` and ``query`` do.
    """
    places = at or {}

    def walk(value: Any, position: Position, in_map: bool) -> Any:
        if check is not None:
            check()
        if isinstance(value, str):
            return places.get(position, clean_text)(value)
        if isinstance(value, (list, tuple, set, frozenset)):
            return [walk(item, (*position, "*"), in_map) for item in value]
        if value is None or isinstance(value, (bool, int, float, date)):
            return value
        if not isinstance(value, dict):
            return REDACTED  # bytes and the like (YAML has them): no text to check
        shown: dict[str, Any] = {}
        numbered: dict[str, int] = {}  # by cleaned name, the last number given to it
        for key, item in value.items():
            text = key.decode(errors="replace") if isinstance(key, bytes) else str(key)
            cleaned = name = walk(text, (), False)
            word = without_unseen(text)  # the key as a person reads it
            number = numbered.get(cleaned, 1)
            while name in shown:
                number += 1
                name = f"{cleaned} ({number})"
            numbered[cleaned] = number
            if in_map and DENY_KEY_PATTERN.search(word):
                shown[name] = REDACTED
            else:
                user_map = (
                    in_map or word in maps or (word in _USER_MAPS and isinstance(item, dict))
                )
                shown[name] = walk(item, (*position, text), user_map)
        return shown

    return walk(record, (), False)


def shows_all(
    content: Mapping[str, Any],
    shown: Mapping[str, Any],
    *,
    check: Callable[[], None] | None = None,
) -> bool:
    """Whether a reader who gets *shown* is shown every field of *content* as it is.

    A field that *shown* leaves out is cleaned here, so that a hash over *content*
    never covers a value the reader is not given.
    """
    rest = {key: value for key, value in content.items() if key not in shown}
    return all(shown[k] == v for k, v in content.items() if k in shown) and bool(
        clean_record(rest, check=check) == rest
    )
