"""Call alignment for ``nova diff`` (the private design/spec/diff-report-v1.md).

Model calls: exact ``parent_span_id`` match first, then sequence position.
Tool calls: exact ``(tool_name, arg_hash)`` match, then sequence position.

The span pass only pairs span ids that are unique on both sides: every call of one
``nova capture`` shares the capture's root span, and every capture gets a fresh one,
so span ids alone can neither pair calls within a capture nor across two captures.

The sequence pass anchors on calls whose request is identical (a longest common
subsequence, via :class:`difflib.SequenceMatcher`), so an inserted or deleted call
does not shift every later pairing. Calls between two anchors pair by position --
a changed prompt or model is a *changed* pair, not an add plus a remove. Tool calls
between anchors pair by position only when the tool name matches.

That matcher costs the square of the call count when a few keys repeat (tool names,
a polling agent's requests) and the two sequences differ. Its work is therefore
counted and capped at :data:`MAX_MATCH_WORK`. Below the cap the pairing is the
matcher's, unchanged. Above it, a single forward pass pairs equal calls and
resynchronises after each difference; it takes roughly linear time, is not
guaranteed to find the longest common subsequence, and is reported through
``on_approximate`` so that no surface presents its pairing as exact.
"""

from __future__ import annotations

import hashlib
import json
import logging
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Hashable, Sequence
from difflib import Match, SequenceMatcher
from itertools import accumulate
from typing import Any

from novafabric.capture._tool_codec import CONTENT_EXT, is_withheld_tool_record
from novafabric.capture.media import compared_request_messages

_log = logging.getLogger(__name__)

Call = dict[str, Any]
Pair = tuple[Call | None, Call | None]
#: ``(tag, i1, i2, j1, j2)``, as ``SequenceMatcher.get_opcodes`` returns them.
Opcode = tuple[str, int, int, int, int]

#: Most inner-loop steps the exact matcher may take on one stream: a few seconds
#: of CPython, on a sequence of a few thousand calls of a few repeated keys.
MAX_MATCH_WORK: float = 20_000_000
#: What one element of A costs on top of its candidate matches in B.
_ROW_WORK = 2
#: Equal keys in a row that the bounded pass takes as "back in step".
_RESYNC_RUN = 3
#: How far ahead, on either side, the bounded pass looks for that run.
_RESYNC_WINDOW = 256
#: Equal keys in a row needed to jump further than the window on one side: a
#: short run can reappear far away by chance.
_FAR_RESYNC_RUN = 16


def _arg_hash(arguments: Any) -> str:
    if not isinstance(arguments, dict):
        arguments = {}
    return hashlib.sha256(json.dumps(arguments, sort_keys=True).encode()).hexdigest()[:16]


def _request_key(call: Call) -> str:
    request = {
        "system": call.get("gen_ai.system"),
        "model": call.get("gen_ai.request.model"),
        "messages": compared_request_messages(call),
    }
    return hashlib.sha256(
        json.dumps(request, sort_keys=True, default=str).encode()
    ).hexdigest()


def _tool_key(call: Call) -> tuple[str, str]:
    name = str(call.get("tool_name", ""))
    if is_withheld_tool_record(call):
        # No arguments are stored: the keyed commitment pairs reordered calls.
        block = call["extensions"][CONTENT_EXT]
        digest = block.get("arguments_digest")
        if isinstance(digest, str) and digest:
            return (name, f"{block.get('key_id')}/v{block.get('version')}:{digest}")
    return (name, _arg_hash(call.get("arguments", {})))


class _WorkLimitExceeded(Exception):
    """The exact matcher would take more than :data:`MAX_MATCH_WORK` steps."""


class _CappedMatcher(SequenceMatcher[Hashable]):
    """``SequenceMatcher`` that gives up before it exceeds :data:`MAX_MATCH_WORK`.

    Every search for a longest block visits, for each element of its range of A,
    the positions of that element in B. That count is known before the search, so
    the cap depends only on the two sequences, never on the machine's speed.
    """

    def __init__(self, keys_a: Sequence[Hashable], keys_b: Sequence[Hashable]) -> None:
        super().__init__(None, keys_a, keys_b, autojunk=False)
        occurrences = Counter(keys_b)
        self._work_before = [0, *accumulate(_ROW_WORK + occurrences[k] for k in keys_a)]
        self._work_left = MAX_MATCH_WORK

    def find_longest_match(
        self, alo: int = 0, ahi: int | None = None, blo: int = 0, bhi: int | None = None
    ) -> Match:
        end = len(self._work_before) - 1 if ahi is None else ahi
        self._work_left -= self._work_before[end] - self._work_before[alo]
        if self._work_left < 0:
            raise _WorkLimitExceeded
        return super().find_longest_match(alo, ahi, blo, bhi)


def _run_positions(keys: Sequence[Hashable]) -> dict[tuple[Hashable, ...], list[int]]:
    """Where each run of :data:`_RESYNC_RUN` keys starts, in ascending order.

    The runs at the end of the sequence are shorter, so they only equal the runs
    at the end of the other one.
    """
    positions: dict[tuple[Hashable, ...], list[int]] = {}
    for i in range(len(keys)):
        positions.setdefault(tuple(keys[i : i + _RESYNC_RUN]), []).append(i)
    return positions


def _next_resync(
    keys_a: Sequence[Hashable],
    keys_b: Sequence[Hashable],
    positions_a: dict[tuple[Hashable, ...], list[int]],
    positions_b: dict[tuple[Hashable, ...], list[int]],
    i: int,
    j: int,
) -> tuple[int, int] | None:
    """``(skip_a, skip_b)`` to the nearest equal run after ``(i, j)``, or None.

    Nearest is the fewest calls skipped on both sides together. One side's skip is
    at most :data:`_RESYNC_WINDOW`; the other's is not limited, so a long inserted
    or deleted block is stepped over, when :data:`_FAR_RESYNC_RUN` keys agree there.
    """
    best: tuple[int, int] | None = None
    for skip in range(_RESYNC_WINDOW):
        if best is not None and skip >= sum(best):
            break
        for keys, start, other_keys, positions, other_start, from_a in (
            (keys_a, i, keys_b, positions_b, j, True),
            (keys_b, j, keys_a, positions_a, i, False),
        ):
            if start + skip >= len(keys):
                continue
            found = positions.get(tuple(keys[start + skip : start + skip + _RESYNC_RUN]), [])
            at = bisect_left(found, other_start)
            if at == len(found):
                continue
            other_skip = found[at] - other_start
            if other_skip > _RESYNC_WINDOW and (
                keys[start + skip : start + skip + _FAR_RESYNC_RUN]
                != other_keys[found[at] : found[at] + _FAR_RESYNC_RUN]
            ):
                continue
            if best is None or skip + other_skip < sum(best):
                best = (skip, other_skip) if from_a else (other_skip, skip)
    return best


def _bounded_opcodes(keys_a: Sequence[Hashable], keys_b: Sequence[Hashable]) -> list[Opcode]:
    """One forward pass over both sequences, in place of the exact matcher."""
    positions_a, positions_b = _run_positions(keys_a), _run_positions(keys_b)
    opcodes: list[Opcode] = []

    def emit(tag: str, i1: int, i2: int, j1: int, j2: int) -> None:
        if opcodes and opcodes[-1][0] == tag:
            _, i1, _, j1, _ = opcodes.pop()
        opcodes.append((tag, i1, i2, j1, j2))

    i = j = 0
    while i < len(keys_a) and j < len(keys_b):
        if keys_a[i] == keys_b[j]:
            emit("equal", i, i + 1, j, j + 1)
            i, j = i + 1, j + 1
            continue
        skip = _next_resync(keys_a, keys_b, positions_a, positions_b, i, j)
        if skip is not None:
            emit("replace", i, i + skip[0], j, j + skip[1])
            i, j = i + skip[0], j + skip[1]
            continue
        # Nothing to resynchronise on nearby: take one window position by position.
        for _ in range(min(_RESYNC_WINDOW, len(keys_a) - i, len(keys_b) - j)):
            emit("equal" if keys_a[i] == keys_b[j] else "replace", i, i + 1, j, j + 1)
            i, j = i + 1, j + 1
    if i < len(keys_a) or j < len(keys_b):
        emit("replace", i, len(keys_a), j, len(keys_b))
    return opcodes


def _opcodes(
    keys_a: Sequence[Hashable],
    keys_b: Sequence[Hashable],
    on_approximate: Callable[[], None] | None,
) -> Sequence[Opcode]:
    try:
        return _CappedMatcher(keys_a, keys_b).get_opcodes()
    except _WorkLimitExceeded:
        _log.info(
            "diff alignment work limit reached (%d and %d calls); pairing is approximate",
            len(keys_a),
            len(keys_b),
        )
        if on_approximate is not None:
            on_approximate()
        return _bounded_opcodes(keys_a, keys_b)


def _sequence_align(
    calls_a: list[Call],
    calls_b: list[Call],
    anchor_key: Callable[[Call], Hashable],
    gap: Callable[[list[Call], list[Call]], list[Pair]],
    on_approximate: Callable[[], None] | None = None,
) -> list[Pair]:
    """Anchor on equal keys (LCS), then resolve each gap between anchors with ``gap``."""
    keys_a = [anchor_key(c) for c in calls_a]
    keys_b = [anchor_key(c) for c in calls_b]
    if keys_a == keys_b:
        # The matcher's own answer (one "equal" block), without its cost: with a
        # few repeated keys, such as tool names, it grows with the square of the
        # number of calls.
        return list(zip(calls_a, calls_b, strict=True))
    pairs: list[Pair] = []
    for tag, i1, i2, j1, j2 in _opcodes(keys_a, keys_b, on_approximate):
        if tag == "equal":
            pairs.extend(zip(calls_a[i1:i2], calls_b[j1:j2], strict=True))
        else:
            pairs.extend(gap(calls_a[i1:i2], calls_b[j1:j2]))
    return pairs


def _positional_gap(gap_a: list[Call], gap_b: list[Call]) -> list[Pair]:
    pairs: list[Pair] = list(zip(gap_a, gap_b, strict=False))
    pairs.extend((a, None) for a in gap_a[len(gap_b):])
    pairs.extend((None, b) for b in gap_b[len(gap_a):])
    return pairs


def _same_tool_gap(
    gap_a: list[Call],
    gap_b: list[Call],
    on_approximate: Callable[[], None] | None = None,
) -> list[Pair]:
    # Within a gap, pair by position only where the tool name agrees.
    return _sequence_align(
        gap_a,
        gap_b,
        lambda c: str(c.get("tool_name", "")),
        lambda ga, gb: [(a, None) for a in ga] + [(None, b) for b in gb],
        on_approximate,
    )


def align_model_calls(
    calls_a: list[Call],
    calls_b: list[Call],
    *,
    on_approximate: Callable[[], None] | None = None,
) -> list[Pair]:
    """Align model calls by span_id first, then by sequence position.

    ``on_approximate`` is called when the sequence pass reached
    :data:`MAX_MATCH_WORK`, so its pairing is approximate.
    """
    spans_a = Counter(c.get("parent_span_id") or "" for c in calls_a)
    spans_b = Counter(c.get("parent_span_id") or "" for c in calls_b)
    unique = {s for s in spans_a if s and spans_a[s] == 1 and spans_b.get(s) == 1}

    b_by_span = {c.get("parent_span_id"): c for c in calls_b if c.get("parent_span_id") in unique}
    span_pairs: list[Pair] = [
        (a, b_by_span[a.get("parent_span_id")])
        for a in calls_a
        if a.get("parent_span_id") in unique
    ]
    rest_a = [c for c in calls_a if c.get("parent_span_id") not in unique]
    rest_b = [c for c in calls_b if c.get("parent_span_id") not in unique]
    return span_pairs + _sequence_align(
        rest_a, rest_b, _request_key, _positional_gap, on_approximate
    )


def align_tool_calls(
    calls_a: list[Call],
    calls_b: list[Call],
    *,
    on_approximate: Callable[[], None] | None = None,
) -> list[Pair]:
    """Align tool calls by (tool_name, arg_hash), then sequence position.

    The exact pass ignores order -- parallel tool calls may finish in a different
    order on every run -- and uses each B call at most once. Only the calls left
    over pair by position, and only with a call of the same tool name.
    ``on_approximate`` is called when that second pass reached
    :data:`MAX_MATCH_WORK`, so its pairing is approximate.
    """
    # Last index first, so that pop() hands out each key's calls in their order.
    unused_b: dict[tuple[str, str], list[int]] = {}
    for j in range(len(calls_b) - 1, -1, -1):
        unused_b.setdefault(_tool_key(calls_b[j]), []).append(j)

    exact: dict[int, int] = {}
    for i, a in enumerate(calls_a):
        slots = unused_b.get(_tool_key(a))
        if slots:
            exact[i] = slots.pop()

    used_b = set(exact.values())
    rest_a = [a for i, a in enumerate(calls_a) if i not in exact]
    rest_b = [b for j, b in enumerate(calls_b) if j not in used_b]
    rest_pairs = _same_tool_gap(rest_a, rest_b, on_approximate)
    rest_by_a = {id(a): b for a, b in rest_pairs if a is not None}

    pairs: list[Pair] = []
    for i, a in enumerate(calls_a):
        pairs.append((a, calls_b[exact[i]] if i in exact else rest_by_a.get(id(a))))
    pairs.extend((None, b) for a, b in rest_pairs if a is None)
    return pairs
