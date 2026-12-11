"""RegexDetector refuses an empty pattern list instead of detecting nothing.

``RegexDetector(patterns=[])`` (or ``make_detector({"patterns": []})``) built a
detector that never matched, so the PII gate backed by it reported every payload
as clean (``redacted_count == 0``) without having looked for anything.
"""

from __future__ import annotations

import re

import pytest

from novafabric.compliance.pii.detector import RegexDetector, make_detector


def test_empty_pattern_list_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one pattern"):
        RegexDetector(patterns=[])


def test_make_detector_with_empty_patterns_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one pattern"):
        make_detector({"backend": "regex", "patterns": []})


def test_none_still_means_the_built_in_patterns() -> None:
    spans = RegexDetector(patterns=None).detect("mail alice@example.com")
    assert [s.entity_type for s in spans] == ["EMAIL"]


def test_one_custom_pattern_is_used() -> None:
    detector = RegexDetector(
        patterns=[{"entity_type": "TICKET", "pattern": re.compile(r"TCK-\d+"), "score": 0.9}]
    )
    spans = detector.detect("see TCK-42 and alice@example.com")
    assert [s.entity_type for s in spans] == ["TICKET"]
