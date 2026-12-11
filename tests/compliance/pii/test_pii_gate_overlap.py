# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""PIIDetectionGate: overlapping detector spans are redacted as one region.

Each span used to be replaced right-to-left with indices into the original
text. When two spans overlapped, the second replacement sliced the already
rewritten string at original offsets, so the tail of the wider match (an
e-mail's ``@domain``) survived in plaintext next to a garbled token.
"""

from __future__ import annotations

import re

import pytest

from novafabric.compliance.pii.detector import CustomDetector, PIISpan, RegexDetector
from novafabric.compliance.pii.gate import PIIDetectionGate, PIIScanError

_TOKEN = re.compile(r"\[REDACTED:sha256:[0-9a-f]{64}:([A-Z+]+)\]")


def _gate(tmp_path, pepper: bytes, detector) -> PIIDetectionGate:
    return PIIDetectionGate(
        detector=detector, pepper=pepper, legal_hold_dir=tmp_path / "legal_hold"
    )


def _fixed(*spans: PIISpan) -> CustomDetector:
    return CustomDetector(lambda _text: list(spans))


def test_phone_inside_email_leaves_no_plaintext(tmp_path, pepper) -> None:
    # The default PHONE pattern matches the 10-digit run inside the local part.
    gate = _gate(tmp_path, pepper, RegexDetector())
    text = "reach jdoe2125551234@example.com today"
    result = gate.scan({"m": text}, capsule_id="CAP-OVL-1")
    out = result.payload["m"]

    for fragment in ("jdoe", "2125551234", "@example.com", "example.com"):
        assert fragment not in out
    tokens = _TOKEN.findall(out)
    assert tokens == ["EMAIL+PHONE"]
    assert _TOKEN.sub("<T>", out) == "reach <T> today"
    # Both detections stay in the manifest, each under its own rule id.
    assert result.redacted_count == 2
    assert sorted(e.detection_rule_id for e in result.manifest.entries) == ["EMAIL", "PHONE"]


def test_partial_overlap_is_one_region(tmp_path, pepper) -> None:
    text = "AAAAABBBBBCCCCCDDDDDtail!"
    gate = _gate(
        tmp_path,
        pepper,
        _fixed(PIISpan(0, 10, "A", 0.9), PIISpan(5, 20, "B", 0.9)),
    )
    out = gate.scan({"m": text}, capsule_id="CAP-OVL-2").payload["m"]
    assert _TOKEN.sub("<T>", out) == "<T>tail!"
    assert _TOKEN.findall(out) == ["A+B"]


def test_contained_span_keeps_text_after_outer_span(tmp_path, pepper) -> None:
    text = "0123456789abcdefghij-kept"
    gate = _gate(
        tmp_path,
        pepper,
        _fixed(PIISpan(0, 20, "OUTER", 0.9), PIISpan(5, 10, "INNER", 0.9)),
    )
    out = gate.scan({"m": text}, capsule_id="CAP-OVL-3").payload["m"]
    assert _TOKEN.sub("<T>", out) == "<T>-kept"
    assert _TOKEN.findall(out) == ["OUTER+INNER"]


def test_adjacent_spans_are_not_merged(tmp_path, pepper) -> None:
    text = "aaaaabbbbb rest"
    gate = _gate(
        tmp_path,
        pepper,
        _fixed(PIISpan(5, 10, "B", 0.9), PIISpan(0, 5, "A", 0.9)),
    )
    result = gate.scan({"m": text}, capsule_id="CAP-OVL-4")
    out = result.payload["m"]
    assert _TOKEN.sub("<T>", out) == "<T><T> rest"
    assert _TOKEN.findall(out) == ["A", "B"]
    assert result.redacted_count == 2


@pytest.mark.parametrize(
    "span",
    [
        PIISpan(3, 99, "X", 0.9),  # past the end of the value
        PIISpan(-1, 2, "X", 0.9),  # negative start
        PIISpan(4, 2, "X", 0.9),  # inverted
        PIISpan(2, 2, "X", 0.9),  # empty
    ],
)
def test_invalid_span_fails_closed(tmp_path, pepper, span: PIISpan) -> None:
    gate = _gate(tmp_path, pepper, _fixed(span))
    with pytest.raises(PIIScanError, match="invalid span"):
        gate.scan({"m": "short value"}, capsule_id="CAP-OVL-5")
