"""A recorded list over its cap is refused before any item of it is validated."""

from __future__ import annotations

import pytest

from novafabric.cli.embodied import teleop_handoffs_of, timing_entries_of
from novafabric.embodied.teleop import MAX_HANDOFFS, HandoffOrderError
from novafabric.embodied.timing import MAX_CLOCK_DOMAINS, ClockDomainConflictError


def test_too_many_handoffs_are_refused_before_validation() -> None:
    with pytest.raises(HandoffOrderError, match="record cap"):
        teleop_handoffs_of([None] * (MAX_HANDOFFS + 1))


def test_too_many_clock_domains_are_refused_before_validation() -> None:
    with pytest.raises(ClockDomainConflictError, match="entry cap"):
        timing_entries_of([None] * (MAX_CLOCK_DOMAINS + 1))
