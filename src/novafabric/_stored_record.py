"""A stored record that cannot be read: one error, with a text that is safe to show.

A row can hold text that is not JSON, JSON of the wrong type, or a word where a time belongs: a
partial restore, a manual edit or a writer of another version leaves such a row. The parser's own
error can repeat what is stored, so it is chained and noted for the log, and never the message.
Both servers answer :class:`StoredRecordError` with a 422, its message and an error reference.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

__all__ = [
    "StoredRecordError",
    "named_record",
    "reading_stored_record",
    "reading_stored_text",
    "stored_json",
    "text_or_bytes",
    "undecodable_column",
]


class StoredRecordError(ValueError):
    """A stored record cannot be read. The message holds nothing that is stored."""


def named_record(exc: StoredRecordError) -> str:
    """The message and which record it is: for who runs a command, never for a client."""
    # The chained cause is left out: it can repeat what is stored.
    notes = "; ".join(getattr(exc, "__notes__", ()))
    return f"{exc} ({notes})" if notes else str(exc)


@contextmanager
def reading_stored_record(what: str, key: object = None) -> Iterator[None]:
    """Turn a parse error of the block into a :class:`StoredRecordError` about *what*.

    *key* identifies the record in the server log, and is not part of the message.
    """
    try:
        yield
    except StoredRecordError:
        raise
    except (ValueError, TypeError, RecursionError) as exc:
        error = StoredRecordError(f"{what} cannot be read")
        if key is not None:
            error.add_note(f"the record is {key!r}")
        raise error from exc


def undecodable_column(exc: sqlite3.OperationalError) -> str | None:
    """The column that *exc* says is not UTF-8 text, or None when it is another error.

    The error's own text goes on to repeat what is stored.
    """
    found = re.match(r"Could not decode to UTF-8 column '(\w*)'", str(exc))
    return found[1] if found else None


@contextmanager
def reading_stored_text(what: str, key: object = None) -> Iterator[None]:
    """Turn sqlite3's error for a row with text that is not UTF-8 into :class:`StoredRecordError`.

    sqlite3 raises it while it fetches the row, before any column can be looked at. Nothing else
    is turned: a store that is locked or damaged is not a damaged record.
    """
    try:
        yield
    except sqlite3.OperationalError as exc:
        if undecodable_column(exc) is None:
            raise
        error = StoredRecordError(f"{what} cannot be read")
        if key is not None:
            error.add_note(f"the record is {key!r}")
        raise error from exc


def text_or_bytes(raw: bytes) -> str | bytes:
    """A ``text_factory`` for sqlite3: text that is not UTF-8 comes back as its bytes.

    Without it sqlite3 refuses the whole query for one such text, and quotes it in the error.
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


def stored_json[T](text: Any, kind: type[T]) -> T:
    """The *kind* that the JSON *text* holds; :class:`TypeError` when it holds another type."""
    value = json.loads(text)
    if not isinstance(value, kind):
        raise TypeError(f"expected a JSON {kind.__name__}, found {type(value).__name__}")
    return value
