"""make_detector has no "custom" backend; its docstring used to list one.

``make_detector({"backend": "custom"})`` always raised ValueError while the
docstring advertised ``"custom"`` as a supported value. The docstring and the
error now point at :class:`CustomDetector`, which is how a custom detector is built.
"""

from __future__ import annotations

import pytest

from novafabric.compliance.pii.detector import CustomDetector, PIISpan, make_detector


def test_custom_backend_is_refused_with_a_pointer() -> None:
    with pytest.raises(ValueError, match="CustomDetector"):
        make_detector({"backend": "custom"})


def test_docstring_no_longer_lists_custom_as_a_backend() -> None:
    doc = make_detector.__doc__ or ""
    assert '``"regex"`` (default) | ``"presidio"``.' in doc
    assert '| ``"custom"``' not in doc


def test_custom_detector_is_the_supported_route() -> None:
    detector = CustomDetector(lambda text: [PIISpan(0, 3, "X", 1.0)] if text else [])
    assert detector.detect("abcdef") == [PIISpan(0, 3, "X", 1.0)]
    assert detector.detect("") == []
