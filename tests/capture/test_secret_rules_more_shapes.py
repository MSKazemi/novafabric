"""Credential shapes pack 0.15.11 added: prefixed vendor keys, webhook paths and two headers.

Every value is fake and built from pieces.
"""

from __future__ import annotations

import json

import pytest

from novafabric.capture.secrets import (
    redact_json_strings,
    redact_secrets_in_text,
    rules_newer_than,
)
from novafabric.support_bundle._redact import redact_line

_A = "Ab3dEf6hIj" * 8
_HEX = "0123456789abcdef" * 2

_KEYS = {
    "npm-token": "npm" + "_" + _A[:36],
    "pypi-token": "pypi-" + "AgE" + _A[:60],
    "databricks-token": "da" + "pi" + _HEX,
    "sendgrid-api-key": "SG" + "." + _A[:22] + "." + _A[:43],
    "google-oauth-client-secret": "GOC" + "SPX-" + _A[:28],
    "google-oauth-access-token": "ya29" + "." + _A[:60],
    "vault-token": "hvs" + "." + _A[:40],
    "age-secret-key": "AGE-SECRET-" + "KEY-1" + "QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L" * 2,
    "xai-api-key": "xai" + "-" + _A[:80],
    "openai-userless-key": "sk-" + "None-" + _A[:40],
}


@pytest.mark.parametrize("rule", sorted(_KEYS))
def test_a_bare_key_is_masked_in_a_capsule_and_in_a_bundle(rule: str) -> None:
    value = _KEYS[rule]
    assert redact_secrets_in_text(f"key {value} end") == f"key [REDACTED:{rule}] end"
    assert value not in redact_line(f"key {value} end")


@pytest.mark.parametrize(
    "before, secret, after, rule",
    [
        ("https://api.telegram.org/bot", "123456789:" + _A[:35], "/sendMessage",
         "telegram-bot-token"),
        ("https://hooks.slack.com/services/", "T000/B000/" + _A[:24], "",
         "webhook-url-secret"),
        ("https://discord.com/api/webhooks/", "1234567890/" + _A[:60], "",
         "webhook-url-secret"),
        ("Authorization: Basic ", "dXNlcjpwYXNz" + "d29yZA==", "", "basic-auth-header"),
        ("Cookie: ", "a=b; session=" + _A[:20], "", "cookie-header"),
        ("Set-Cookie: ", "sid=" + _A[:20] + "; Path=/; HttpOnly", "", "cookie-header"),
        ('curl --cookie "', "sid=" + _A[:20], '" http://h/', "cookie-header"),
    ],
)
def test_only_the_secret_part_is_replaced(
    before: str, secret: str, after: str, rule: str
) -> None:
    assert redact_secrets_in_text(before + secret + after) == f"{before}[REDACTED:{rule}]{after}"


def test_a_header_in_a_structure_is_masked() -> None:
    held = {
        "Authorization": "Basic " + "dXNlcjpwYXNz",
        "headers": {"Cookie": "sid=" + _A[:20]},
        "argv": ["Basic " + "dXNlcjpwYXNz"],
    }
    assert redact_json_strings(held) == {
        "Authorization": "Basic [REDACTED:basic-auth-header]",
        "headers": {"Cookie": "[REDACTED:cookie-header]"},
        "argv": ["Basic [REDACTED:basic-auth-header]"],
    }
    line = json.dumps({"Authorization": held["Authorization"]})
    assert "dXNlcjpwYXNz" not in redact_secrets_in_text(line)


@pytest.mark.parametrize(
    "text",
    [
        "HTTP Basic authentication is used",
        "Authorization Basic Authentication",
        "cookie_secret_name = settings.cookie",
        "cookies = response.cookies",
        "cookie = request.cookies.get('x')",
        "Cookie: sid=${SID}",
        "Cookie: theme=dark",
        "set_cookie(key='session', value=token)",
        "npm_config_registry=https://registry.example",
        "the vault hvs.example",
    ],
)
def test_text_that_holds_no_credential_stays(text: str) -> None:
    assert redact_secrets_in_text(text) == text


def test_an_earlier_pack_is_compared_without_these_rules() -> None:
    newer = rules_newer_than("0.15.10")
    assert set(_KEYS) <= newer
    assert {"telegram-bot-token", "webhook-url-secret", "basic-auth-header",
            "cookie-header"} <= newer
    value = _KEYS["npm-token"]
    assert redact_json_strings({"cmd": value}, pack="0.15.10") == {"cmd": value}
