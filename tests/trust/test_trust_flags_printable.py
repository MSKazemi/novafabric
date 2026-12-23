"""A trust flag message is printed to a terminal; the capsule chooses its words."""

from __future__ import annotations

from novafabric.trust.novaseal.capsule_verify import capture_tampered_error
from novafabric.trust.trust_flags import CaptureFlags


def test_capture_tampered_message_spells_control_characters() -> None:
    flags = CaptureFlags(capture_tampered="x\x1bc\ny")

    (message,) = flags.problems()

    assert "\x1b" not in message
    assert "\n" not in message
    assert "x\\x1bc\\ny" in message
    assert flags.capture_tampered == "x\x1bc\ny"  # JSON answers keep the raw value


def test_verify_tamper_error_spells_control_characters() -> None:
    error = capture_tampered_error("x\x1bc\ny")

    assert "\x1b" not in error
    assert "x\\x1bc\\ny" in error
