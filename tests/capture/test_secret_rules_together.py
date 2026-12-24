"""Together keys: the prefixes in use, and what the bare 64-hex rule keeps."""

from __future__ import annotations

import hashlib

import pytest

from novafabric.capture.secrets import redact_secrets_in_text, scan_text_rule_ids
from novafabric.support_bundle._redact import redact_line

# Built from pieces so that no push protection reads them as real keys.
_BODY = "Ab1Cd2Ef3G" * 4 + "h-_"
PROJECT = "tg" + "p_v1_" + _BODY
ORGANIZATION = "tg" + "o_v1_" + _BODY
HEX = hashlib.sha256(b"x").hexdigest()


@pytest.mark.parametrize("key", [PROJECT, ORGANIZATION])
@pytest.mark.parametrize("before", ["my key is ", "TOGETHER_API_KEY=", '{"api_key": "', ""])
def test_a_current_key_is_redacted_whole(key: str, before: str) -> None:
    text = f"{before}{key}"
    assert scan_text_rule_ids(text) == ["together-prefixed-key"]
    assert redact_secrets_in_text(text) == f"{before}[REDACTED:together-prefixed-key]"
    assert key not in redact_line(text)


@pytest.mark.parametrize("text", ["tgp_v1_...", "keys start with tgp_v1_ or tgo_v1_", "tgp_v1_abc"])
def test_a_mention_of_the_prefix_stays(text: str) -> None:
    for redact in (redact_secrets_in_text, redact_line):
        assert redact(text) == text


@pytest.mark.parametrize("text", [HEX, f"$ openssl rand -hex 32\n{HEX}\n", f"SESSION_SECRET={HEX}"])
def test_a_bare_64_hex_value_is_still_masked(text: str) -> None:
    """A generated password looks like this, often with no name beside it."""
    assert scan_text_rule_ids(text) == ["together-api-key"]
    assert HEX not in redact_secrets_in_text(text)


def test_a_digest_written_with_its_algorithm_stays() -> None:
    assert redact_secrets_in_text(f"sha256:{HEX}") == f"sha256:{HEX}"
