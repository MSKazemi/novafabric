"""A private key that was cut off does not take the name or prefix of the value after it.

Without an END line the key rule reads on into the next lines. A name (``password``) or
the start of a token (``glpat``) is base64 too, and once it was part of the key the rule
that reads the value behind it could no longer see it. The key material and every other
value here are synthetic and assembled at runtime.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from novafabric.capture.secrets import (
    SecretScannerV0,
    pack_can_be_repeated,
    redact_secrets_in_text,
)

RUN_ID = "01HX0000000000000000000000"
BEGIN = "-----BEGIN " + "PRIVATE KEY-----"
END = "-----END " + "PRIVATE KEY-----"
BODY = "MIIEsyntheticNOTAREALKEY0123456789abcdefghijklmnopqrstuvwxyzABCD"
#: A last line shorter than any run that counts whatever follows it.
SHORT = "q9Z8/y7X6=="
VALUE = "Zq7" + "hunter2xyz99"
MASKED_KEY = "[REDACTED:private-key]"

_SIGNATURE = "NOTREAL0synthetic1value2for3tests4only5ab"
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiJzeW50aGV0aWMifQAA" + "." + _SIGNATURE
#: A header long enough to be taken for a line of a key, were no separator behind it.
LONG_JWT = (
    "eyJ" + "hbGciOiJSUzI1NiIsImtpZCI6InN5bnRoZXRpYy1rZXktaWQifQ"
    + ".eyJ" + "zdWIiOiJzeW50aGV0aWMifQAA" + "." + _SIGNATURE
)
TOKENS = {
    "jwt": ("jwt", JWT),
    "jwt-long-header": ("jwt", LONG_JWT),
    "gitlab": ("gitlab-token", "glpat" + "-NOTAREAL0token1value2"),
    "slack": ("slack-token", "xox" + "b-000000000000-" + "NOTAREALSLACKTOKEN00"),
    "stripe": ("stripe-live-key", "sk_" + "live_" + "NOTAREAL0stripe1value2"),
}


@pytest.mark.parametrize(
    "line",
    [
        "password: {}",
        "token = {}",
        "api_key={}",
        "client_secret: {}",
        "export PASSWORD={}",
    ],
)
def test_a_named_value_after_a_cut_off_key_is_masked(line: str) -> None:
    out = redact_secrets_in_text(f"{BEGIN}\n{BODY}\n{line.format(VALUE)}\nnext")

    assert out == (
        f"{BEGIN}\n{MASKED_KEY}\n{line.format('[REDACTED:named-secret-value]')}\nnext"
    )


def test_an_assignment_that_reads_as_base64_stays_masked() -> None:
    # `password=...` is all base64 characters, so its line goes with the key as before.
    out = redact_secrets_in_text(f"{BEGIN}\n{BODY}\npassword={VALUE}\n")

    assert out == f"{BEGIN}\n{MASKED_KEY}\n"


@pytest.mark.parametrize("case", sorted(TOKENS))
@pytest.mark.parametrize("before", ["", "token "], ids=["alone", "after-a-word"])
def test_a_token_after_a_cut_off_key_keeps_its_own_rule(case: str, before: str) -> None:
    rule_id, token = TOKENS[case]

    out = redact_secrets_in_text(f"{BEGIN}\n{BODY}\n{before}{token}\nnext")

    assert out == f"{BEGIN}\n{MASKED_KEY}\n{before}[REDACTED:{rule_id}]\nnext"


@pytest.mark.parametrize("case", sorted(TOKENS))
def test_a_token_right_after_the_begin_line_keeps_its_own_rule(case: str) -> None:
    rule_id, token = TOKENS[case]

    out = redact_secrets_in_text(f"{BEGIN}\n{token}\n")

    assert token not in out and f"[REDACTED:{rule_id}]" in out


def test_a_jwt_on_the_last_line_of_a_cut_off_key_is_not_taken_into_it() -> None:
    out = redact_secrets_in_text(f"{BEGIN}\n{BODY} {JWT}")

    assert out == f"{BEGIN}\n{MASKED_KEY} [REDACTED:jwt]"


_CUT = f"{BEGIN}\n{BODY}\n"


@pytest.mark.parametrize(
    "text",
    [
        _CUT + f"password: {VALUE}",
        _CUT + f"\n\n   \npassword: {VALUE}",
        (_CUT + f"password: {VALUE}\n").replace("\n", "\r\n"),
        _CUT.replace("\n", "\\n") + f"password: {VALUE}",
        json.dumps({"out": _CUT + f"password: {VALUE}"}),
        json.dumps({"out": json.dumps({"out": _CUT + f"password: {VALUE}"})}),
        f"key: |\n  {BEGIN}\n  {BODY}\n  password: {VALUE}\n",
        f"-{BEGIN}\n-{BODY}\n-password: {VALUE}\n",
        f"10:11:12 {BEGIN}\n10:11:12 {BODY}\n10:11:12 password: {VALUE}\n",
        _CUT + f"app.env:db_password: {VALUE}",
        _CUT + f"password:{VALUE}!x",
        _CUT + f"password\x1b[0m: {VALUE}",
        _CUT + f"\x1b[36mpassword\x1b[0m: {VALUE}",
        json.dumps({"out": _CUT + f"password\x1b[0m: {VALUE}"}),
        _CUT + f'password="!{VALUE}"',
    ],
    ids=[
        "plain", "blank-lines", "crlf", "written", "json", "json-twice", "yaml",
        "diff", "log-stamp", "grep", "no-space", "colour-after-name",
        "coloured-name", "json-colour", "quoted",
    ],
)
def test_the_value_is_masked_however_the_output_is_printed(text: str) -> None:
    out = redact_secrets_in_text(text)

    assert VALUE not in out
    assert BODY not in out


@pytest.mark.parametrize(
    "ending",
    [
        "", "\n", "   \n", "\t\n", "\r\n", "\r", "\x00", "...", "...\n", "\u2026\n",
        "\x1b[0m\n", "\x1b[0m", "\\u001b[0m\\n", "\\033[0m\n", "$\n", "^M$\n", "\\\n",
        " |\n", "\\n", "\\r\\n", "\\u000a", "\\", '"', '"}', '"}]\n', "'\n", "',\n",
        '", "next"', "' # end\n", '\\"}', '\\"\\n', "\\u0022}", "&#13;\n", "-----",
        "</key>", "<br>", ",\n", ");\n",
    ],
)
def test_the_last_line_of_a_cut_off_key_stays_masked(ending: str) -> None:
    out = redact_secrets_in_text(f"{BEGIN}\n{BODY}\n{SHORT}{ending}")

    assert SHORT not in out and BODY not in out
    assert out.startswith(f"{BEGIN}\n{MASKED_KEY}")


@pytest.mark.parametrize(
    "line",
    [
        f"{BODY}  # truncated",
        f"{BODY} (cut here)",
        f"INFO {BODY}",
        f"INFO {BODY} # truncated",
        f"{SHORT} {BODY}",
        f"{SHORT}\t{BODY} {BODY}",
    ],
    ids=["comment", "note", "level", "level-and-comment", "parts", "tab-parts"],
)
def test_a_further_line_with_more_on_it_stays_masked(line: str) -> None:
    out = redact_secrets_in_text(f"{BEGIN}\n{BODY}\n{line}\n")

    assert BODY not in out


def test_a_key_joined_onto_one_line_and_wrapped_goes_whole() -> None:
    parts = [BODY, f"{SHORT} {BODY}", f"{SHORT} {BODY} {BODY}", SHORT]

    out = redact_secrets_in_text("\n".join([BEGIN, *parts, END]))

    assert out == f"{BEGIN}\n{MASKED_KEY}\n{END}"


def test_a_scan_of_a_capsule_masks_both(tmp_path: Path) -> None:
    out = tmp_path / "outputs" / "stdout.txt"
    out.parent.mkdir(parents=True)
    out.write_text(f"{BEGIN}\n{BODY}\npassword: {VALUE}\n", encoding="utf-8")

    proof = SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID).scan_and_redact()

    text = out.read_text(encoding="utf-8")
    assert VALUE not in text and BODY not in text
    assert {f["rule_id"] for f in proof["findings"]} == {"private-key", "named-secret-value"}


def test_a_pack_that_read_more_of_a_cut_off_key_cannot_be_repeated() -> None:
    assert not pack_can_be_repeated("0.15.8")
    assert not pack_can_be_repeated("0.15.9")
    assert pack_can_be_repeated("0.15.10")


@pytest.mark.parametrize(
    "unit",
    [
        "A" * 8 + "\x1b[0m" * 50_000 + "x",
        ("abc" + " " * 100 + "\n") * 2_000,
        "A" * 100_000 + ".x",
        "ab \n" * 50_000,
        "abc" + ")" * 200_000 + "x",
        "abc" + " " * 200_000 + "x",
        "abc" + "\\" * 100_000,
        "abc" + "\x1b]" * 100_000,
        "abc " + "A" * 200_000 + "!",
    ],
    ids=[
        "colour-codes", "trailing-blanks", "long-run", "short-lines", "brackets",
        "blanks", "backslashes", "open-sequences", "long-part",
    ],
)
def test_a_long_further_line_does_not_backtrack(unit: str) -> None:
    started = time.monotonic()
    redact_secrets_in_text(f"{BEGIN}\n{BODY}\n{unit}")
    assert time.monotonic() - started < 20
