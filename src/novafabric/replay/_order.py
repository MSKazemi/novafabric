"""Which recorded calls cannot be told apart by the order they were made in.

Records are written in the order calls *finish*; a replay serves them in the order calls
are *made*. For calls that did not overlap the two orders agree. For calls in flight at
the same time they need not, so their order says nothing about which answer is whose.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

#: A span that overlaps every other: nothing says when the call was made.
_ALWAYS = ("", "\U0010ffff")


def span_of(record: Mapping[str, Any]) -> tuple[str, str]:
    """``(started_at, finished_at)`` of *record* as text; unbounded when one is missing."""
    started, finished = record.get("started_at"), record.get("finished_at")
    if isinstance(started, str) and isinstance(finished, str):
        return started, finished
    return _ALWAYS


def overlaps(one: tuple[str, str], other: tuple[str, str]) -> bool:
    """Whether two calls were in flight at the same time."""
    return one[0] < other[1] and other[0] < one[1]


def overlapping_different(
    spans: Sequence[tuple[str, str]], answers: Sequence[str]
) -> set[int]:
    """The positions whose span overlaps that of a call answered differently.

    Two sweeps in start order, each keeping the two best spans with distinct answers,
    so a long run of repeated calls costs no more than sorting it.
    """
    order = sorted(range(len(spans)), key=lambda i: spans[i])
    found: set[int] = set()
    # Against calls started earlier: does one of them finish after this one starts?
    latest: list[tuple[str, str]] = []
    for i in order:
        start, finish = spans[i]
        if any(answer != answers[i] and end > start for end, answer in latest):
            found.add(i)
        latest = _best(latest, (finish, answers[i]), largest=True)
    # Against calls started later: does one of them start before this one finishes?
    earliest: list[tuple[str, str]] = []
    for i in reversed(order):
        start, finish = spans[i]
        if any(answer != answers[i] and begin < finish for begin, answer in earliest):
            found.add(i)
        earliest = _best(earliest, (start, answers[i]), largest=False)
    return found


def _best(
    kept: list[tuple[str, str]], new: tuple[str, str], *, largest: bool
) -> list[tuple[str, str]]:
    """The two most extreme ``(time, answer)`` pairs of *kept* and *new*, one per answer."""
    out: list[tuple[str, str]] = []
    for time, answer in sorted([*kept, new], reverse=largest):
        if all(answer != other for _, other in out):
            out.append((time, answer))
    return out[:2]
