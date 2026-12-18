"""Pin the digest that stands for a matched secret in the redaction proof.

``match_hash`` and the ``hash`` replacement marker are written into capsules, so
their values must never drift. Two cases, as built in ``_match_digest``:

* A machine-issued token (an API key, a cloud secret) is hashed with plain SHA-256,
  so a holder of a candidate key can check whether that key leaked (ADR-0009).
* A value a person chose (``url-password``) is guessable, so it is keyed with a
  per-process random key that is never written: a reader of the capsule cannot
  test candidates against it.
"""

from __future__ import annotations

import hashlib

import pytest

from novafabric.capture import secrets

_TOKEN = "sk-ant-" + "Ab3" * 10
_TOKEN_SHA256 = "23405ea1c57db0696e77bfb521fae5a279ccfa260d87d267df08e554be49260e"

_CHOSEN = "hunter2"
_FIXED_KEY = bytes(range(32))
_CHOSEN_HMAC_UNDER_FIXED_KEY = "8629d712da366318588317f3f98c728c71d4819f843d95db8803c019c561c1e7"
_CHOSEN_PLAIN_SHA256 = "f52fbd32b2b3b86ff88ef6c490628285f482af15ddcb29541f94bcf526a3f6c7"


def test_token_digest_is_the_pinned_plain_sha256() -> None:
    assert secrets._match_digest("anthropic-api-key", _TOKEN) == _TOKEN_SHA256
    # The pinned literal is the stdlib SHA-256 of the value, nothing else.
    assert hashlib.sha256(_TOKEN.encode()).hexdigest() == _TOKEN_SHA256


def test_token_hash_replacement_marker_is_pinned() -> None:
    marker = secrets._replacement("anthropic-api-key", "hash", _TOKEN)
    assert marker == f"[REDACTED:anthropic-api-key:sha256:{_TOKEN_SHA256[:8]}]"


def test_guessable_digest_is_the_pinned_hmac_under_the_process_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(secrets, "_digest_key", lambda: _FIXED_KEY)
    digest = secrets._match_digest("url-password", _CHOSEN)
    assert digest == _CHOSEN_HMAC_UNDER_FIXED_KEY
    assert digest != _CHOSEN_PLAIN_SHA256


def test_guessable_digest_never_equals_the_plain_sha256() -> None:
    # With the real, unwritten process key a reader holding a guess cannot match it.
    assert secrets._match_digest("url-password", _CHOSEN) != _CHOSEN_PLAIN_SHA256
    assert "url-password" in secrets._GUESSABLE_RULES


def test_process_key_is_stable_within_a_process_and_32_bytes() -> None:
    key = secrets._digest_key()
    assert len(key) == 32
    assert secrets._digest_key() is key
    assert secrets._match_digest("url-password", _CHOSEN) == secrets._match_digest(
        "url-password", _CHOSEN
    )
