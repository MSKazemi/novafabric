"""A list with a ceiling, for a report that is built from a file a caller wrote."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypeVar

__all__ = ["CappedList"]

_T = TypeVar("_T")


class CappedList(list[_T]):
    """Takes no item past *most* (``None``: no ceiling) through ``append`` or ``extend``.

    What is past it is dropped as it arrives, so it is never held. A caller that has to
    say a report was cut asks for one more than it shows.
    """

    def __init__(self, most: int | None = None) -> None:
        super().__init__()
        self._most = most

    def append(self, item: _T) -> None:
        if self._most is None or len(self) < self._most:
            super().append(item)

    def extend(self, items: Iterable[_T]) -> None:
        for item in items:
            self.append(item)
