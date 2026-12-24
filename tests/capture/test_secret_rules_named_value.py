"""``named-secret-value``: a value of unknown shape directly after a secret's name.

Fake keys are built from two pieces: push protection scans the public mirror's bytes.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from novafabric.capture.secrets import (
    _RULES,
    SecretScannerV0,
    redact_json_strings,
    redact_secrets_in_text,
    scan_text_rule_ids,
)

KEY = "nova_test" + "_sk_1234567890_should_be_redacted"
PASSWORD = "hunter2" + "Correct!"
MARK = "[REDACTED:named-secret-value]"


@pytest.mark.parametrize(
    ("before", "value", "after"),
    [
        ("api_key=", KEY, ""),
        ("API_KEY: ", KEY, " service=ml"),
        ("level=debug api_key=", KEY, " x"),
        ("NOVA_FAKE_API_KEY=", KEY, "\n"),
        ("api key: ", KEY, ""),
        ("secret=", PASSWORD, ""),
        ("password=", PASSWORD, ""),
        ("DB_PASSWORD = ", PASSWORD, ""),
        ('client_secret="', PASSWORD, '"'),
        ("token = '", PASSWORD, "'"),
        ("host=db user=admin password=", PASSWORD, " port=1"),
        ("AccessKey=", "Ab3/dEf6+Ij9" + "Kl==", ";x"),
        ("async_token=", PASSWORD, ""),
        ("a=1&oauth_token_secret=", "hdhd0244" + "k9j7ao03", "&b"),
    ],
)
def test_the_value_after_a_secret_name_is_masked(before: str, value: str, after: str) -> None:
    assert redact_secrets_in_text(before + value + after) == before + MARK + after
    assert scan_text_rule_ids(before + value + after) == ["named-secret-value"]


@pytest.mark.parametrize(
    "text",
    [
        "token=None", "max_tokens: 100", "password=args.password", "password=args.password2()",
        "token = oauth2_id_token.fetch_id_token(request)", "secret_key = s3_connection",
        "token=make_token12(x)", "password=os.environ['DB1_PASSWORD']", 'token == "abc12345678"',
        "token=<your-token-1234>", "token=${TOKEN_1234}", "password=$DB1_PASSWORD",
        "api_key=your-api-key-1234", "api_key=xxxxxxxx1234", "password=********1",
        "token: sha256:0123456789abcdef", "secret: md5-0123456789abcdef",
        "secret=vault:kv/data/db1", "token=env:DB1_TOKEN", "token=https://h.example/oauth2/token",
        "secret=/run/secrets/db1", "arn:aws:secretsmanager:*:*:secret:aws/ssm/3p1",
        "next_token=tok12345678", '"x" nextPageToken: tok12345678', "Next page token: tok12345678",
        "continuation_token='tok_hop1'", "existingSecret=nova-pg-1",
        "password=hunter2", "password=correcthorsebattery", "token: 123456789012",
        '{"password": "' + PASSWORD + '"}', "password=[REDACTED:github-token]",
        "tokenizer=bert12345", "the token expires in 3600s", "secretary: room12345",
    ],
)
def test_what_is_no_secret_stays_readable(text: str) -> None:
    assert redact_secrets_in_text(text) == text
    assert "named-secret-value" not in scan_text_rule_ids(text)


def test_a_rule_that_knows_the_value_names_it(tmp_path: Path) -> None:
    token = "ghp_" + "Ab3dEf6hIj" * 3 + "Kl3mNp"
    text = f"token={token}"
    assert redact_secrets_in_text(text) == "token=[REDACTED:github-token]"
    assert scan_text_rule_ids(text) == ["github-token"]
    (tmp_path / "outputs").mkdir()
    out = tmp_path / "outputs" / "stdout.txt"
    out.write_text(f"{text}\nsecret={KEY}\n")
    proof = SecretScannerV0(capsule_dir=tmp_path, run_id="01TEST").scan_and_redact()
    assert [f["rule_id"] for f in proof["findings"]] == ["github-token", "named-secret-value"]
    assert out.read_text() == f"token=[REDACTED:github-token]\nsecret={MARK}\n"


def test_the_part_before_a_known_key_is_masked_and_reported() -> None:
    token = "ghp_" + "Ab3dEf6hIj" * 3 + "Kl3mNp"
    text = f"token=abcd1234-{token}"
    assert redact_secrets_in_text(text) == f"token={MARK}[REDACTED:github-token]"
    assert scan_text_rule_ids(text) == ["github-token", "named-secret-value"]


@pytest.mark.parametrize(
    "value",
    [f"password={PASSWORD} x", f'password="{PASSWORD}" x', {"password": PASSWORD}, ["token", KEY]],
)
def test_a_stored_line_and_its_structure_are_masked_alike(value: object) -> None:
    """Digests are taken over the masked structure, and the line is what is stored."""
    for separators in ((",", ":"), (", ", ": ")):
        line = redact_secrets_in_text(json.dumps({"v": value}, separators=separators))
        assert json.loads(line) == redact_json_strings({"v": value})


def test_a_binary_with_a_named_value_is_kept(tmp_path: Path) -> None:
    (tmp_path / "outputs").mkdir()
    blob = tmp_path / "outputs" / "blob.bin"
    data = b"\x00\x01\x02" * 50 + f"token={KEY}".encode() + b"\x00" * 50
    blob.write_bytes(data)
    SecretScannerV0(capsule_dir=tmp_path, run_id="01TEST").scan_and_redact()
    assert blob.read_bytes() == data


@pytest.mark.parametrize(
    "unit", ["token=", "password:", "token=a1b2c3d4(", "a", "secret=a.", "token = a_b.", "api key "]
)
def test_a_5_mb_line_takes_linear_time(unit: str) -> None:
    pattern = _RULES[-1]["pattern"]
    assert _RULES[-1]["id"] == "named-secret-value"

    def cpu(size: int) -> float:
        text = (unit * (size // len(unit) + 1))[:size]
        start = time.process_time()
        for _ in pattern.finditer(text):
            pass
        return time.process_time() - start

    small, large = cpu(1_250_000), cpu(5_000_000)
    assert large < 30
    assert large <= 12 * max(small, 0.05), (small, large)


def test_a_value_in_a_5_mb_line_is_masked() -> None:
    line = "x " * 1_250_000 + "api_key=" + KEY + " y" * 1_250_000
    start = time.process_time()
    match = _RULES[-1]["pattern"].search(line)
    assert match is not None and match.group(1) == KEY
    assert time.process_time() - start < 10
