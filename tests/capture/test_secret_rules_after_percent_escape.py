"""Provider keys right after an escape that ends in a letter or a digit (packs 0.14.1
and 0.15.1).

``%2FAKIA…`` ends its escape in ``F``, so the key read as the end of a longer word and
stayed in the capsule. The rules that go by shape alone keep that boundary on purpose.
"""

from __future__ import annotations

import hashlib
import json
import random
import string
import time
from pathlib import Path
from urllib.parse import quote

import pytest

from novafabric.capture.secrets import SecretScannerV0, redact_secrets_in_text

KEYS = {
    "aws-access-key-id": "AKIA" + "QZ7XK2M4PZT3W6RN",
    "github-token": "ghp" + "_" + "Ab3dEf6hIj" * 3 + "Kl3mNp",
    "github-fine-grained-pat": "github" + "_pat_" + "11" + "A" * 20 + "_" + "Ab3dEf6hIj" * 5,
    "jwt": "eyJ" + "hbGciOiJI." + "eyJ" + "zdWIiOiIx." + "c2lnbmF0dXJl",
    "slack-token": "xoxb" + "-123456789012-" + "Ab3dEf6h",
    "google-api-key": "AIza" + "a1B2c" * 7,
    "gitlab-token": "glpat" + "-" + "a1B2" * 6,
    "stripe-live-key": "sk" + "_live_" + "a1B2" * 6,
}
ESCAPES = [
    "%2F", "%2f", "%20", "%22", "%3A", "%3D", "%252F", "%253d", "%25252F", r"\x00", r"\x2f",
    # Pack 0.15.1: the other escapes of Python, C, JSON and shell strings, also written twice.
    r"\0", r"\7", r"\01", r"\012", r"\377", r"\a", r"\b", r"\f", r"\n", r"\r", r"\t", r"\v",
    r"\\n", r"\\t", r"\\0", r"\u0000", r"\U0001f511", r"\\U0001F511",
]
#: A colour code before a key, raw and as a JSON, Python, C or shell string writes it.
COLOURS = ["\x1b[0m", r"\u001b[32m", r"\x1b[0m", r"\x1B[1;31m", r"\033[0m", r"\33[1m", r"\e[38;5;196m"]


@pytest.mark.parametrize("escape", ESCAPES)
@pytest.mark.parametrize("rule", KEYS)
def test_a_provider_key_right_after_an_escape_is_masked(rule: str, escape: str) -> None:
    key, mask = KEYS[rule], f"[REDACTED:{rule}]"
    # The dot: a letter and the 39 characters of a Google key read as a Cohere key.
    text = f"GET /x?u=a.{escape}{key}%2Fb 200"
    shown = f"GET /x?u=a.{escape}{mask}%2Fb 200"
    assert redact_secrets_in_text(text) == shown
    assert redact_secrets_in_text(shown) == shown
    line = json.dumps({"m": json.dumps({"t": text})})
    assert redact_secrets_in_text(line) == json.dumps({"m": json.dumps({"t": shown})})


@pytest.mark.parametrize("rule", KEYS)
def test_a_provider_key_in_an_encoded_url_is_masked(rule: str) -> None:
    url = f"https://h.example/cb/{KEYS[rule]}?a=1"
    for _ in range(3):
        url = quote(url, safe="")
        assert KEYS[rule] not in redact_secrets_in_text(f"/x?next={url}&b=2")


@pytest.mark.parametrize("colour", COLOURS)
@pytest.mark.parametrize("rule", KEYS)
def test_a_provider_key_right_after_a_colour_code_is_masked(rule: str, colour: str) -> None:
    out = redact_secrets_in_text(f"key: a.{colour}{KEYS[rule]} ok")
    assert out == f"key: a.{colour}[REDACTED:{rule}] ok"
    assert redact_secrets_in_text(out) == out


@pytest.mark.parametrize("before", [*ESCAPES, *COLOURS])
def test_a_bearer_token_right_after_an_escape_is_masked(before: str) -> None:
    token = "Zx9kQ2mN" + "p7LwZx9k"
    assert token not in redact_secrets_in_text(f"b'a{before}Bearer {token}'")
    kept = f"b'a{before}bearer authentication is used'"
    assert redact_secrets_in_text(kept) == kept


@pytest.mark.parametrize("before", ["", " ", "Authorization: ", *ESCAPES, *COLOURS])
@pytest.mark.parametrize(
    "pair",
    ["oauth2_password='{}'", 'my_v2_api_key="{}"', "x-2026-client-secret={}", "db1.password: {}"],
)
def test_a_secret_name_after_bearer_still_names_its_value(pair: str, before: str) -> None:
    value = "Hunter" + "2pw81xy"
    out = redact_secrets_in_text(f"a.{before}Bearer {pair.format(value)} ok")
    assert out == f"a.{before}Bearer {pair.format('[REDACTED:named-secret-value]')} ok"


@pytest.mark.parametrize("rest", ["", " password=x", " next", ", token: none"])
def test_a_token_that_ends_as_a_name_does_is_still_masked(rest: str) -> None:
    token = "Zx9kQ2mN" + "p7LwZx9ktoken="
    out = redact_secrets_in_text(f"a Bearer {token}{rest}")
    assert out == f"a Bearer [REDACTED:bearer-token]{rest}"


def test_a_token_that_runs_into_a_name_is_masked() -> None:
    token = "43GQ5zZH" + "wZKVJ9jz"
    out = redact_secrets_in_text(f'a Bearer {token}_token:"Hunter2pw81xy"')
    assert token not in out


@pytest.mark.parametrize(
    "before",
    ["2F", "x2F", "%2FA", "%G2F", r"\y2f", "AAA", "012", r"\88", r"\qq", r"\0A", r"\U0001f51", "[0m"],
)
@pytest.mark.parametrize("rule", KEYS)
def test_a_key_shape_inside_a_longer_word_is_kept(rule: str, before: str) -> None:
    text = f"id {before}{KEYS[rule]} ok"
    assert redact_secrets_in_text(text) == text


@pytest.mark.parametrize("escape", ["%2F", "%3a", "%20", "%252f", r"\x2f", r"\0", r"\012", r"\v"])
@pytest.mark.parametrize("value", [
    hashlib.sha1(b"a").hexdigest(), "Ab3dEf6hIj" * 4, "Ab3dEf6hIjK5mN7p" * 2,
    "0b7e3f7a-3c55-4c8e-9b3a-0d6f1c2e4a5b", "input", "keyboard", "eyJust", "xoxo", "glass",
])
def test_an_ordinary_word_or_id_after_an_escape_is_kept(value: str, escape: str) -> None:
    text = f"GET /x?u=a{escape}{value}%2Fb 200"
    assert redact_secrets_in_text(text) == text


def test_an_encoded_digest_keeps_its_value() -> None:
    """The rule for 64 hex characters is not widened: `sha256%3a<hex>` is a content address."""
    text = "/v2/x/manifests/sha256%3a" + hashlib.sha256(b"a").hexdigest()
    assert redact_secrets_in_text(text) == text


def test_random_encoded_text_is_kept() -> None:
    rng = random.Random(7)
    alphabet = string.ascii_letters + string.digits + "/+=:&? "
    for _ in range(300):
        text = quote("".join(rng.choice(alphabet) for _ in range(30)), safe="")
        assert redact_secrets_in_text(f"/x?d={text}") == f"/x?d={text}"


def test_the_scanner_masks_them_in_a_capsule(tmp_path: Path) -> None:
    text = " ".join(f"/x?u=a%2F{key}" for key in KEYS.values())
    (tmp_path / "tool-calls.jsonl").write_text(json.dumps({"arguments": {"u": text}}) + "\n")
    proof = SecretScannerV0(tmp_path, "01HXAY7M5JZ8R7K4P9DPBYK2WX").scan_and_redact()
    stored = (tmp_path / "tool-calls.jsonl").read_text()
    assert not [rule for rule, key in KEYS.items() if key in stored]
    assert {finding["rule_id"] for finding in proof["findings"]} >= set(KEYS)


@pytest.mark.parametrize("run", ["%2F", "%25", "%2FAKIA", "%2FeyJ", "%2Fghp_", r"\x2f", "e", "%",
                                 r"\0", r"\012AKIA", r"\U0001f511eyJ", r"\033[0m", r"\e[1;31mBearer ",
                                 "Bearer x2_password=", "Bearer a1" + "token" * 9])
def test_a_long_run_of_escapes_is_read_in_linear_time(run: str) -> None:
    text = run * (400_000 // len(run))
    started = time.perf_counter()
    redact_secrets_in_text(text)
    assert time.perf_counter() - started < 5.0
