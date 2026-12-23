"""Groq (``gsk_``) and Perplexity (``pplx-``) keys are redacted; short look-alikes stay."""

from __future__ import annotations

import pytest

from novafabric.capture.secrets import redact_secrets_in_text, scan_text_rule_ids
from novafabric.support_bundle._redact import redact_line

# Built from two pieces so that no push protection reads them as real keys.
GROQ = "gs" + "k_" + "Ab1Cd2Ef3G" * 5 + "xy"
PERPLEXITY = "pp" + "lx-" + "Ab1Cd2Ef3G" * 4 + "Hj4Kl5Mn"


@pytest.mark.parametrize(
    ("rule_id", "key"), [("groq-api-key", GROQ), ("perplexity-api-key", PERPLEXITY)]
)
def test_key_in_prompt_text_is_redacted(rule_id: str, key: str) -> None:
    text = f"my key is {key} ok"
    assert scan_text_rule_ids(text) == [rule_id]
    assert redact_secrets_in_text(text) == f"my key is [REDACTED:{rule_id}] ok"
    assert key not in redact_line(text)


@pytest.mark.parametrize("text", ["model pplx-7b-online", "gsk_live_flag", "pplx-embed-v1"])
def test_short_look_alikes_stay(text: str) -> None:
    for redact in (redact_secrets_in_text, redact_line):
        assert redact(text) == text
