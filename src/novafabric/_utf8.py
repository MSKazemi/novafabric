"""Text that has no UTF-8 form.

A ``\\ud800`` escape in JSON or YAML decodes to a surrogate: the string passes a
type check, then fails where it is stored or answered. Check or replace it in
the decoded value; the document that spells it is plain ASCII.
"""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from typing import Any

__all__ = ["encodable", "encodable_answer", "unencodable_field"]

#: Most characters of a field's name repeated back.
_MAX_NAME_CHARS = 64


def encodable(value: Any) -> Any:
    """*value*, what its containers hold included, as an answer can carry it.

    Surrogates become U+FFFD, and so do the bytes of bytes that are not UTF-8 (YAML's
    ``!!binary`` loads as bytes). An integer too long for ``str()`` and JSON becomes ``None``.

    Two surrogates that make a pair become their one character. A tuple or set, as YAML's
    ``!!pairs`` and ``!!set`` load, comes back as the list an answer would hold, and a
    dataclass as the mapping of its fields.
    """
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, int) and value.bit_length() > 64:
        try:
            str(value)
        except ValueError:
            return None
    if isinstance(value, dict):
        return {encodable(k): encodable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [encodable(v) for v in value]
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: encodable(getattr(value, f.name)) for f in fields(value)}
    return value


def encodable_answer(body: dict[str, Any]) -> dict[str, Any]:
    """:func:`encodable` of a route's answer, typed as one."""
    answer: dict[str, Any] = encodable(body)
    return answer


def unencodable_field(data: dict[Any, Any]) -> str | None:
    """The top-level key of *data* under which a string has no UTF-8 form, else ``None``.

    Each container is read once, however many times aliases repeat it.
    """
    stack: list[tuple[Any, Any]] = [(key, key) for key in data]
    stack += data.items()
    seen: set[int] = set()
    while stack:
        field, value = stack.pop()
        if isinstance(value, str):
            try:
                value.encode()
            except UnicodeEncodeError:
                # Not spelled when it is not text: ``str()`` of a long number raises.
                if not isinstance(field, str):
                    return "(a key that is not text)"
                return str(encodable(field))[:_MAX_NAME_CHARS]
        elif isinstance(value, dict | list | tuple | set) and id(value) not in seen:
            seen.add(id(value))
            if isinstance(value, dict):
                stack += [(field, key) for key in value]
                stack += [(field, item) for item in value.values()]
            else:
                stack += [(field, item) for item in value]
    return None
