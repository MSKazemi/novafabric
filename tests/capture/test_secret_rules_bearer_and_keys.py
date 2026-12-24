"""Bearer tokens, JWTs, PEM private keys, vendor tokens and access_token URL values.

Every credential here is synthetic and assembled at runtime, so the source holds no
contiguous provider-shaped token.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import yaml

from novafabric.capture.secrets import (
    SecretScannerV0,
    redact_json_strings,
    redact_secrets_in_text,
    scan_text_rule_ids,
)
from novafabric.support_bundle._redact import redact_line

RUN_ID = "01HX0000000000000000000000"

FAKE = "NOTREAL0synthetic1value2for3tests4only5ab"
OPAQUE = "Zx9" + FAKE[:30]
JWT = (
    "eyJ" + "hbGciOiJub25lIn0AAAA"
    + ".eyJ" + "zdWIiOiJzeW50aGV0aWMifQAA"
    + "." + FAKE
)
BODY = "MIIEsyntheticNOTAREALKEY0123456789abcdefghijklmnopqrstuvwxyzABCD"
TAIL = "q9Z8/y7X6+w5V4u3T2=="
BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
END = "-----END " + "RSA PRIVATE KEY-----"
PEM = f"{BEGIN}\n{BODY}\n{BODY}\n{TAIL}\n{END}"
SLACK = "xox" + "b-000000000000-" + "NOTAREALSLACKTOKEN00"
GOOGLE = "AIza" + "SyNOTAREALGOOGLEKEY0123456789abcdef"
GITLAB = "glpat" + "-NOTAREAL0token1value2"
STRIPE = "sk_" + "live_" + "NOTAREAL0stripe1value2"
ACCESS = "NOTAREAL0access1token2"

CASES = {
    "bearer-header": ("bearer-token", f"Authorization: Bearer {OPAQUE}", OPAQUE),
    "bearer-header-short": ("bearer-token", "authorization: bearer abcdEFGH", "abcdEFGH"),
    "bearer-bare": ("bearer-token", f"retry with Bearer {OPAQUE} please", OPAQUE),
    "jwt": ("jwt", f"token {JWT} expired", JWT),
    "pem": ("private-key", PEM, BODY),
    "pem-truncated": ("private-key", f"{BEGIN}\n{BODY}\n{BODY}", BODY),
    "pem-encrypted-header": (
        "private-key",
        f"{BEGIN}\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0A1B2C\n\n{BODY}\n{END}",
        BODY,
    ),
    "slack": ("slack-token", f"SLACK={SLACK}", SLACK),
    "google": ("google-api-key", f"key {GOOGLE} set", GOOGLE),
    "gitlab": ("gitlab-token", f"git clone with {GITLAB}", GITLAB),
    "stripe": ("stripe-live-key", f"charge using {STRIPE}", STRIPE),
    "access-token-query": (
        "url-access-token", f"GET https://h.example/cb?a=1&access_token={ACCESS}&b=2", ACCESS,
    ),
    "access-token-fragment": (
        "url-access-token", f"https://h.example/cb#access_token={ACCESS}", ACCESS,
    ),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_credential_is_detected_and_removed(case: str) -> None:
    rule_id, text, secret = CASES[case]
    assert rule_id in scan_text_rule_ids(text)
    out = redact_secrets_in_text(text)
    assert secret not in out
    assert f"[REDACTED:{rule_id}]" in out


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_jsonl_line_stays_parseable_and_holds_no_value(case: str) -> None:
    _, text, secret = CASES[case]
    line = json.dumps({"content": text, "after": "kept"}, separators=(",", ":"))
    out = json.loads(redact_secrets_in_text(line))
    assert secret not in out["content"]
    assert out["after"] == "kept"


def test_the_whole_pem_body_goes_and_the_frame_stays() -> None:
    out = redact_secrets_in_text(f"before\n{PEM}\nafter")
    assert out == f"before\n{BEGIN}\n[REDACTED:private-key]\n{END}\nafter"


def test_a_pem_body_of_ordinary_64_character_lines_leaves_no_line() -> None:
    # A 64-character base64 line holds runs the shape rules would mask first,
    # leaving the rest of the key in clear.
    lines = [("A1b2C3d4E5f6G7h8" * 2 + "+" + "Q9r8S7t6U5v4W3x2" * 2)[:64] for _ in range(20)]
    out = redact_secrets_in_text("\n".join([BEGIN, *lines, END]))
    assert "A1b2C3d4" not in out and "Q9r8S7t6" not in out


def test_words_after_a_truncated_key_on_its_line_are_kept() -> None:
    out = redact_secrets_in_text(f"{BEGIN}\n{BODY} was cut off")
    assert out == f"{BEGIN}\n[REDACTED:private-key] was cut off"


@pytest.mark.parametrize("separator", [" ", "\t"])
def test_a_key_joined_onto_one_line_goes_whole(separator: str) -> None:
    out = redact_secrets_in_text(separator.join([BEGIN, BODY, BODY, TAIL, END]))
    assert "MIIE" not in out and "q9Z8" not in out and out.endswith(END)


def test_an_authorization_header_in_a_structure_is_masked() -> None:
    out = redact_json_strings({"headers": {"Authorization": "Bearer abcdEFGH"}})
    assert out["headers"]["Authorization"] == "Bearer [REDACTED:bearer-token]"


FALSE_POSITIVES = [
    "Use a bearer token to authenticate.",
    "The API supports bearer authentication/authorization-code flows.",
    "the bearer of this letter",
    "Authorization: Bearer <your-token>",
    'curl -H "Authorization: Bearer $TOKEN" https://h.example',
    "Authorization: Bearer ${ACCESS_TOKEN}",
    "bearer BearerTokenAuthenticationPolicy",
    f"{BEGIN} is the first line of a PEM file",
    "-----BEGIN " + "PUBLIC KEY-----\n" + BODY,
    "-----BEGIN " + "CERTIFICATE-----\n" + BODY,
    "a JWT starts with eyJhbGciOi and has three parts",
    "export SLACK_TOKEN=xoxb-your-token-here",
    "task_live_reload_configuration_value",
    "set sk_test_" + "NOTAREAL0stripe1value2 for tests",
    "https://h.example/cb?access_token=<token>",
    "https://h.example/cb?access_token=${TOKEN}",
    "the access_token=None default",
    "install glpat-docs from the wiki",
]


@pytest.mark.parametrize("text", FALSE_POSITIVES)
def test_ordinary_text_is_left_alone(text: str) -> None:
    assert redact_secrets_in_text(text) == text
    assert scan_text_rule_ids(text) == []


@pytest.mark.parametrize(
    "make",
    [
        lambda n: "eyJ" * (n // 3),
        lambda n: "eyJaaaaaaaaaa." * (n // 14),
        lambda n: BEGIN + "\\" * n,
        lambda n: BEGIN * (n // len(BEGIN)),
        lambda n: BEGIN + "\n" + "A" * 16 + " \n" * (n // 2),
        lambda n: "bearer " + "a" * n,
        lambda n: "bearer " * (n // 7),
        lambda n: "authorization " * (n // 14),
        lambda n: "authorization" + " " * n,
        lambda n: "?access_token=" * (n // 14),
        lambda n: "xoxb-" * (n // 5),
    ],
)
def test_the_new_rules_stay_linear(make) -> None:  # type: ignore[no-untyped-def]
    def cpu(n: int) -> float:
        text = make(n)
        start = time.process_time()
        redact_secrets_in_text(text)
        return time.process_time() - start

    small = min(cpu(20_000) for _ in range(2))
    large = min(cpu(160_000) for _ in range(2))
    assert large < 12
    assert large <= 24 * max(small, 0.05)


def test_the_scanner_redacts_them_in_a_capsule(tmp_path: Path) -> None:
    (tmp_path / "tool-calls.jsonl").write_text(
        "".join(json.dumps({"r": text}) + "\n" for _, text, _ in CASES.values())
    )
    (tmp_path / "env.lock").write_text(yaml.safe_dump({"k": PEM}))
    proof = SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID).scan_and_redact()
    written = (tmp_path / "tool-calls.jsonl").read_text() + (tmp_path / "env.lock").read_text()
    for _, _, secret in CASES.values():
        assert secret not in written
    assert BODY not in written
    assert {f["rule_id"] for f in proof["findings"]} >= {rule for rule, _, _ in CASES.values()}
    for line in (tmp_path / "tool-calls.jsonl").read_text().splitlines():
        json.loads(line)


@pytest.mark.parametrize("secret", [GOOGLE, GITLAB, STRIPE])
def test_the_support_bundle_covers_the_vendor_tokens(secret: str) -> None:
    assert secret not in redact_line(f"failed for {secret} here")


@pytest.mark.parametrize("at", [0, 5, 15, 16, 40])
@pytest.mark.parametrize("escape", ["\\/", "\\\\\\/"])
def test_a_key_with_an_escaped_slash_is_masked_wherever_it_is(at: int, escape: str) -> None:
    body = BODY[:at] + escape + BODY[at:]
    text = f"{BEGIN}\\n{body}\\n{BODY}\\n{END}"
    out = redact_secrets_in_text(text)
    assert BODY[-20:] not in out and out.startswith(BEGIN) and out.endswith(END)
    assert "private-key" in scan_text_rule_ids(text)
