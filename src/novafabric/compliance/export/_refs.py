"""Shape and name checks for operator-supplied evidence refs.

A status is derived from whether a ref is there, so a value of the wrong shape must be refused:
a bare string would otherwise be read as one ref per character. A misspelt name must be refused
too: dropped, a ``partial`` flag would leave its item reading as complete.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence


def require_known_names(
    field: str, names: Iterable[object], known: Sequence[str], *, noun: str = "name"
) -> None:
    """Raise :class:`ValueError` if *field* holds a name that is not in *known*."""
    unknown = sorted(repr(name) for name in names if name not in known)
    if unknown:
        raise ValueError(
            f"{field} has unknown {noun}(s) {', '.join(unknown)}; allowed: {', '.join(known)}"
        )


def require_str_list(field: str, value: object) -> list[str]:
    """Return *value* as a list of non-blank strings, else raise :class:`ValueError`."""
    if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, Iterable):
        raise ValueError(f"{field} must be a list of strings, got {type(value).__name__}")
    items = list(value)
    if any(not isinstance(item, str) or not item.strip() for item in items):
        raise ValueError(f"{field} must contain only non-empty strings")
    return items
