"""Type checks for routes that take a plain JSON object as their body.

Such a route reads its fields by hand. Without a check, the string ``"false"``
is true, a string where a list belongs is read one character at a time, and a
number where text belongs is a ``500``.

Only the type of a value that is present is checked. An absent field and
``null`` pass, keys a route does not name are ignored, and which fields are
required stays with the route.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from fastapi import HTTPException

__all__ = ["require_types", "require_utf8"]


def require_utf8(**fields: object) -> None:
    """Refuse with ``422`` the first field whose text has no UTF-8 form.

    A JSON ``\\ud800`` escape decodes to such a string: it passes a type check,
    then fails wherever it is written or answered.

    Raises:
        HTTPException: the detail names the field, never its value.
    """
    for name, value in fields.items():
        for text in value if isinstance(value, list) else [value]:
            if not isinstance(text, str):
                continue
            try:
                text.encode()
            except UnicodeEncodeError:
                raise HTTPException(
                    status_code=422, detail=f"{name} is not valid Unicode text"
                ) from None


def _is_string_array(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def require_types(
    body: Mapping[str, Any],
    *,
    strings: Sequence[str] = (),
    booleans: Sequence[str] = (),
    objects: Sequence[str] = (),
    string_arrays: Sequence[str] = (),
) -> None:
    """Refuse with ``422`` the first named field of *body* that has another type.

    Raises:
        HTTPException: the detail names the field, never its value.
    """
    checks: tuple[tuple[Sequence[str], Callable[[object], bool], str], ...] = (
        (strings, lambda v: isinstance(v, str), "a string"),
        (booleans, lambda v: isinstance(v, bool), "a boolean"),
        (objects, lambda v: isinstance(v, dict), "an object"),
        (string_arrays, _is_string_array, "an array of strings"),
    )
    for keys, fits, kind in checks:
        for key in keys:
            value = body.get(key)
            if value is not None and not fits(value):
                raise HTTPException(status_code=422, detail=f"{key} must be {kind}")
