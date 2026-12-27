"""``--mode semantic``: the mean pairwise similarity of the recorded responses, bounded.

The number of pairs grows with the square of the number of responses, and the cost of
one ``difflib.SequenceMatcher`` pair with the length of its texts, so both have a limit,
and the whole comparison has a time limit. A comparison that reaches any of them has
measured only part of the run: it gets no score, only a statement of what was compared.

A pair with an empty response (a turn that only calls tools) needs no comparison, so it
counts toward neither the pair limit nor the time: it is 1.0 when both are empty, else 0.0.
When every response is empty, no text can be compared and there is no score.
"""

from __future__ import annotations

import difflib
import itertools
import math
import random
import time
from collections.abc import Iterable
from dataclasses import dataclass

#: Every pair of 316 responses with text. One pair of 2,000-character responses took
#: 0.6 to 4 ms when this was chosen (dense text of 10,000 characters: 30 ms).
MAX_PAIRS = 50_000
#: Characters of one response that are compared. A pair cannot be interrupted, so this
#: is what bounds one; a run with a longer response gets no score.
MAX_CHARS = 10_000
#: Checked between pairs, so the last pair can finish past it.
TIME_LIMIT_SECONDS = 180.0


@dataclass(frozen=True)
class Similarity:
    #: ``None`` when there is nothing to compare, or when the comparison was cut.
    score: float | None
    #: Why there is no score.
    reason: str | None = None
    #: A limit was reached: the run was compared only in part.
    incomplete: bool = False


def _pair(index: int) -> tuple[int, int]:
    """The *index*-th pair ``i < j``, counted by ``j`` and then ``i``."""
    j = (1 + math.isqrt(8 * index + 1)) // 2
    return index - j * (j - 1) // 2, j


def compare_responses(texts: list[str]) -> Similarity:
    """The mean ``SequenceMatcher`` ratio over every pair of *texts*, when it can be had."""
    if len(texts) < 2:
        # A score needs two responses to compare. 1.0 here was a perfect
        # score built from no data (review replay-lineage-registry-09).
        return Similarity(None, (
            f"fewer than 2 model responses ({len(texts)}); "
            "there is nothing to compare, so no similarity score"
        ))
    filled = [text for text in texts if text]
    if not filled:
        # Equal empty strings would average 1.0 whatever the turns did.
        return Similarity(None, (
            f"none of the {len(texts)} model responses has text, "
            "so no text was compared and there is no similarity score"
        ))
    empty = len(texts) - len(filled)
    total = len(filled) * (len(filled) - 1) // 2
    pairs: Iterable[tuple[int, int]]
    if total <= MAX_PAIRS:
        pairs = itertools.combinations(range(len(filled)), 2)
    else:
        # Spread over all pairs; the fixed seed makes two replays compare the same ones.
        pairs = map(_pair, random.Random(0).sample(range(total), MAX_PAIRS))

    deadline = time.monotonic() + TIME_LIMIT_SECONDS
    ratios: list[float] = []
    compared: set[int] = set()
    for i, j in pairs:
        if time.monotonic() >= deadline:
            break
        ratios.append(difflib.SequenceMatcher(
            None, filled[i][:MAX_CHARS], filled[j][:MAX_CHARS]
        ).ratio())
        compared.update((i, j))

    long_texts = sum(len(text) > MAX_CHARS for text in filled)
    # A limit, or having no other response with text, can leave one in no pair.
    unpaired = sum(
        len(text) > MAX_CHARS and k not in compared for k, text in enumerate(filled)
    )
    cut = []
    if len(ratios) < total:
        limit = (
            f"the time limit of {TIME_LIMIT_SECONDS:g} s"
            if len(ratios) < min(total, MAX_PAIRS) else f"the limit of {MAX_PAIRS} pairs"
        )
        cut.append(
            f"{len(ratios)} of {total} pairs of responses with text compared ({limit})"
        )
    if long_texts:
        cut.append(
            f"{long_texts} of {len(filled)} responses with text are longer than "
            f"{MAX_CHARS} characters"
            + (
                f" and were compared only on their first {MAX_CHARS}" if not unpaired
                else f", the most that is compared of one response, and {unpaired} of "
                "them were in no compared pair"
            )
        )
    if not cut:
        every = len(texts) * (len(texts) - 1) // 2
        both_empty = empty * (empty - 1) // 2
        return Similarity(round((sum(ratios) + both_empty) / every, 4))
    seen = (
        f"; the mean over the compared pairs is {sum(ratios) / len(ratios):.4f}, "
        "which is not a score of the run"
        if ratios else "; no text was compared"
    )
    return Similarity(None, (
        f"incomplete comparison: {'; '.join(cut)}{seen}, so no similarity score"
    ), incomplete=True)
