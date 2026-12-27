"""Secret values that are split, quoted oddly or joined to an escape (ruleset v22).

Each form here left the placeholder, or a part of it, readable in a log line or in an
exported record.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from novafabric.audit.siem_export import redact_record
from novafabric.support_bundle import MASKING_LIMIT_LINES
from novafabric.support_bundle._redact import (
    REDACTED,
    REDACTION_RULESET_VERSION,
    mask_record_text,
    redact_line,
    redact_value,
)

#: Built from pieces: no scanner takes it for a real credential.
_X = "Zq9x" + "Placehold3r"
#: A backslash and an ``n`` as two characters, as a logger writes a line break.
_NL = "\\" + "n"
_TAB = "\\" + "t"

_ROOT = Path(__file__).resolve().parents[1]


def _assert_masked(line: str) -> None:
    for mask in (redact_line, mask_record_text):
        out = mask(line)
        assert _X not in out, f"{mask.__name__}: {out!r}"
        assert REDACTED in out


def _assert_unchanged(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize(
    "line",
    [
        f"Bearer ab'{_X}",
        f"Bearer abcdefghij'{_X}",
        f"Bearer sk-'{_X}",
        f"retry with Bearer ab'{_X} failed",
    ],
)
def test_a_bearer_credential_with_an_apostrophe_is_masked_whole(line: str) -> None:
    _assert_masked(line)


@pytest.mark.parametrize(
    "line",
    [
        "the bearer token's owner",
        "send 'Bearer ' + token",
        "headers = {'x': 'Bearer abc', 'y': 1}",
    ],
)
def test_text_around_bearer_is_unchanged(line: str) -> None:
    _assert_unchanged(line)


@pytest.mark.parametrize(
    "line",
    [
        f"sk-ab'{_X}",
        f"sk-'{_X}",
        f"sk-proj-ab'{_X}",
        f"api_key='sk-'{_X}",
        f"provider rejected sk-ab'{_X} today",
        f"x{_NL}sk-'{_X}",
    ],
)
def test_a_key_split_by_an_apostrophe_is_masked(line: str) -> None:
    _assert_masked(line)


@pytest.mark.parametrize(
    "line",
    [
        f"sk-ab'{_X[:7]}",
        f"sk-ab'{_X[:4]} was rejected",
        "sk-a'9",
        f"sk-'{_X[:4]}",
        f"sk-proj-ab'{_X[:5]}",
        f"sk-ab'-{_X}",
        f"sk-ab'_{_X[:6]}",
        f"sk-'__{_X}",
        f"sk-ab\\'{_X}",
        f"key 'sk-ab\\'{_X[:5]}' was rejected",
    ],
)
def test_a_split_key_with_a_short_or_signed_rest_is_masked(line: str) -> None:
    for masked in (redact_line(line), mask_record_text(line)):
        assert REDACTED in masked
        assert "sk-" not in masked
        assert _X[:4] not in masked


@pytest.mark.parametrize(
    "line",
    [
        "sk-ab'abcd",
        "sk-ab'Q was rejected",
        "api_key='sk-ab'abcd'",
        "sk-proj-ab'aBcDeFg",
        "sk-ab'cd'efgh",
        "sk-abcdefghijklmnopqrstuv'wxyz",
    ],
)
def test_a_split_key_with_a_short_rest_of_letters_is_masked(line: str) -> None:
    for masked in (redact_line(line), mask_record_text(line)):
        assert REDACTED in masked
        assert "sk-" not in masked
        assert "abcd'" not in masked and "BcDe" not in masked and "efgh" not in masked


def test_a_split_key_with_a_long_first_part_is_masked_whole() -> None:
    _assert_masked(f"sk-proj-abcdefghijklmno'{_X}")


@pytest.mark.parametrize(
    "line",
    [
        "sk-learn's-style API",
        "they'll say sk-ab'll do",
        "--prefix 'sk-proj-'prod",
        "models = ['sk-a', 'sk-b']",
        "see the sk-learn's guide",
        "sk-learn's `fit` and sk-image's",
        "the sk-'word' prefix",
        "--prefix 'sk-'prod",
    ],
)
def test_a_word_after_an_apostrophe_without_a_digit_is_no_short_rest(line: str) -> None:
    _assert_unchanged(line)


@pytest.mark.parametrize(
    "line",
    [
        "a key starts with 'sk-' and is long",
        "if value.startswith('sk-'):",
        "prefix = 'sk-' + generated",
        "the task-'collector' step",
        "disk-'Zq9xPlacehold3r' is full",
    ],
)
def test_text_that_only_looks_like_a_split_key_is_unchanged(line: str) -> None:
    _assert_unchanged(line)


@pytest.mark.parametrize(
    "line",
    [
        f"x{_NL}Cookie: a=1; sid={_X}",
        f"x{_NL}Set-Cookie: a=1; sid={_X}",
        f"x{_NL}Authorization: Token {_X}",
        f"x{_TAB}Authorization: Token {_X}",
        f"x%0ACookie: a=1; sid={_X}",
        f"x\x1b[0mCookie: a=1; sid={_X}",
        f"x{_NL}--token {_X}",
        f"x{_NL}--api-key '{_X}'",
        f"x{_TAB}--password {_X}",
        f"x%0A--token {_X}",
        f"x{_NL}-u bob:{_X}",
        f"x{_NL}--user bob:{_X}",
    ],
)
def test_a_secret_after_a_written_escape_is_masked(line: str) -> None:
    _assert_masked(line)


@pytest.mark.parametrize(
    "line",
    [f"x{_NL}--auth {_X}", f"x{_NL}--session-cookie {_X}"],
)
def test_a_record_masks_a_record_only_flag_after_a_written_escape(line: str) -> None:
    assert _X not in mask_record_text(line)


@pytest.mark.parametrize(
    "line",
    ["a--token " + _X, "x_--token " + _X, "xAuthorization-free text", "name-u bob:pw"],
)
def test_a_word_that_only_ends_like_a_flag_or_header_is_unchanged(line: str) -> None:
    _assert_unchanged(line)


@pytest.mark.parametrize(
    "line",
    [
        f'password=";{_X}"',
        f"password=';{_X}'",
        f'password=",{_X}"',
        f'password = ";{_X}" next',
        f'password => ";{_X}"',
        f'api_key: ";{_X}", "n": 1',
        f'(token=";{_X}")',
    ],
)
def test_a_quoted_value_that_starts_with_a_delimiter_is_masked(line: str) -> None:
    _assert_masked(line)


@pytest.mark.parametrize(
    "line",
    [
        f'password="; {_X}"',
        f"password=';  {_X}'",
        f'api_key: "; {_X}", "n": 1',
        f'password="; the {_X}"',
        f'password=";{_X}',
        f'password="; {_X}',
        f"token=';{_X}",
    ],
)
def test_a_value_that_starts_with_a_semicolon_is_masked_also_spaced_or_cut_off(
    line: str,
) -> None:
    _assert_masked(line)


@pytest.mark.parametrize(
    "line",
    [
        f"?token='ab'{_X}'",
        f"GET /x?token='ab'{_X}' 200",
        f"?token='ab'cd'{_X}&n=1",
        f"password: 'ab'{_X}'",
        f"password => 'ab'{_X}'",
    ],
)
def test_a_single_quoted_value_that_holds_an_apostrophe_is_masked_whole(line: str) -> None:
    _assert_masked(line)


def test_a_name_after_a_quoted_value_with_no_space_keeps_its_own_value() -> None:
    _assert_masked(f"password='x'or token='{_X}'")


@pytest.mark.parametrize(
    "line",
    [
        'login("password=", user, "x")',
        'query = "token=";',
        'x = "token=";print("done")',
        'parts = ["token=",",x"]',
        'x = "token="; print("done")',
        'x = "token=";i += 1',
        'join("password=", pw_value, "")',
    ],
)
def test_a_string_that_ends_after_the_name_is_unchanged(line: str) -> None:
    _assert_unchanged(line)


@pytest.mark.parametrize(
    "line",
    [
        f"clientAssertion={_X}",
        f"?clientAssertion={_X}&n=1",
        f"client-assertion: {_X}",
    ],
)
def test_a_camel_case_client_assertion_is_masked(line: str) -> None:
    _assert_masked(line)


def test_a_client_assertion_key_is_masked_and_its_type_is_kept() -> None:
    assert redact_value({"clientAssertion": _X}) == {"clientAssertion": REDACTED}
    kept = {"clientAssertionType": "jwt-bearer"}
    assert redact_value(kept) == kept
    _assert_unchanged("clientAssertionType=jwt-bearer")


@pytest.mark.parametrize(
    "args",
    [
        {"url": f"https://h/x?token=\"ab'{_X}\""},
        {"url": f"https://h/x?token=ab/{_X}&n=1"},
        {"url": f"https://h/x?token='ab'{_X}'"},
        {"token": f"ab/{_X}"},
        {"apiKey": _X, "accessToken": _X, "clientSecret": _X, "clientAssertion": _X},
        {"argv": ["--accessToken", _X, "--apiKey", _X]},
    ],
)
def test_an_older_record_is_masked_when_exported(args: dict[str, object]) -> None:
    out = redact_record({"args": args, "extra": args}, "dashboard")
    assert _X not in repr(out)


@pytest.mark.parametrize(
    "line",
    [
        f"password=ab {_X}",
        f"password=ab <{_X}>",
        f"PASSWORD: a {_X}",
        f"db_passwd = abc {_X}",
        f"client_secret=ab {_X} next",
        f"login passphrase=ab\t{_X}",
    ],
)
def test_the_word_after_a_very_short_password_is_masked(line: str) -> None:
    _assert_masked(line)


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("password=ab wrong again", " wrong again"),
        ("password=ab user=nova_1", " user=nova_1"),
        ("password=ab retry: attempt_2", " retry: attempt_2"),
        ("password=ab --port 5432", " --port 5432"),
        ("secrets=2 mounted read-only", " mounted read-only"),
        ("tokens=12 prompt_1", " prompt_1"),
        ("max_tokens: 5 gpt-4o-mini", " gpt-4o-mini"),
    ],
)
def test_the_next_word_of_a_sentence_is_kept(line: str, kept: str) -> None:
    assert redact_line(line).endswith(kept)


@pytest.mark.parametrize(
    "line", [f"password=abcd {_X}", f"password{_X}", f"-p{_X}", f"--password ab {_X}"]
)
def test_the_forms_the_rules_do_not_cover(line: str) -> None:
    """Pinned so the documented limits stay true; masking more means editing the docs."""
    assert _X in redact_line(line)


def test_the_manifest_and_the_reference_state_the_limits() -> None:
    text = " ".join(MASKING_LIMIT_LINES)
    reference = " ".join((_ROOT / "docs" / "cli-reference.md").read_text("utf-8").split())
    for phrase in (
        "without quotes is replaced only up to the space",
        "right after its name",
        "shorter than four characters is not replaced either",
    ):
        assert phrase in text
        assert phrase in reference


#: A word with no digit and no sign, as a sentence holds.
_WORD = "Zqplace" + "holder"


@pytest.mark.parametrize(
    "line",
    [
        f'password="; {_WORD}"',
        f"db_password='; {_WORD}'",
        f'passwd => "; {_WORD}"',
        f'PWD: ";\t{_WORD}", "n": 1',
        f'passphrase="; {_WORD} {_WORD}" next',
        f'password="; it\'s {_WORD}"',
        f'password="; {_WORD}',
        f"password='; my {_WORD}",
        f'password=";{_WORD}".',
    ],
)
def test_a_password_that_starts_with_a_semicolon_is_masked_without_a_digit(line: str) -> None:
    assert _WORD not in redact_line(line)
    assert _WORD not in mask_record_text(line)


@pytest.mark.parametrize(
    "line",
    [
        'query = "password="; print("done")',
        'query = "password="; run(q, " ok")',
        'x = "password=";print("done")',
        'parts = ["password=";", "]',
        'password_sep = "; "',
        "if line.endswith('password=;'):",
    ],
)
def test_a_string_that_ends_after_a_password_name_is_unchanged(line: str) -> None:
    _assert_unchanged(line)


@pytest.mark.parametrize(
    "line",
    [
        'token="; hunter"',
        'token="; two words here"',
        'sep_token = "; and "',
        'stop_token = "; otherwise "',
        f'api_key="; {_WORD}',
        'echo "token="; continue',
        f'password=", {_X}"',
    ],
)
def test_the_delimiter_first_forms_the_rules_do_not_cover(line: str) -> None:
    """Pinned so the documented limit stays true: ``"; word"`` is also ordinary code."""
    assert redact_line(line) == line


@pytest.mark.parametrize("sign", [*"+=()<>[]{}", "\\"])
@pytest.mark.parametrize("name", ["token", "api_key", "password"])
def test_a_sign_in_a_word_after_a_semicolon_leaves_it_readable(name: str, sign: str) -> None:
    """Pinned so the documented limit stays true."""
    line = f'{name}="; {_WORD}{sign}{_WORD}"'
    assert redact_line(line) == line


@pytest.mark.parametrize(
    "line",
    [
        f'token="; {_WORD}"',
        f"api_key='; {_WORD}'",
        f"token=';\t{_WORD}'",
        f'secret_sep = "; {_WORD}"',
        f'--token="; {_WORD}"',
        f'client_secret = ";{_WORD}".',
        f'token=";{_X}".',
        f'token="; {_WORD}", "n": 1',
    ],
)
def test_one_word_after_a_semicolon_is_masked_without_a_digit(line: str) -> None:
    _assert_masked_word(line)


def _assert_masked_word(line: str) -> None:
    for masked in (redact_line(line), mask_record_text(line)):
        assert _WORD not in masked and _X not in masked
        assert REDACTED in masked


@pytest.mark.parametrize(
    "line",
    [
        f'"password": "; {_WORD}"',
        f"'password' => '; {_WORD}'",
        f'password=\\"; {_WORD}\\"',
        f'cookie="; {_WORD}"',
        f'Authorization="; {_WORD}"',
        f'--token "; {_WORD}"',
        f"token='; ab'{_WORD}'",
    ],
)
def test_the_places_where_a_value_without_a_digit_is_masked(line: str) -> None:
    assert _WORD not in redact_line(line)
    assert _WORD not in mask_record_text(line)


def test_a_record_key_masks_a_value_without_a_digit() -> None:
    assert redact_value({"password": f"; {_WORD}"}) == {"password": REDACTED}


def test_the_manifest_and_the_reference_state_the_delimiter_limit() -> None:
    text = " ".join(MASKING_LIMIT_LINES)
    reference = " ".join((_ROOT / "docs" / "cli-reference.md").read_text("utf-8").split())
    assert "starts with ; and then a space" in text
    assert "shorter than eight characters or holds a space" in text
    for phrase in (
        "one word of eight characters or more",
        '`token="; hunter"` stays readable',
    ):
        assert phrase in reference


def test_the_ruleset_version_says_so() -> None:
    assert REDACTION_RULESET_VERSION == "v30"


@pytest.mark.parametrize(
    "unit",
    [
        "Bearer a'",
        "a'",
        "sk-'",
        "sk-a'",
        f"{_NL}--token ",
        f"{_NL}cookie",
        "%0A--token ",
        'token=";',
        'token=";a',
        "token=\";a\" x",
        "--",
        "password=ab ",
        "password=a 1",
        "secret= ab\t\t",
        'token="; 1 ',
        'token=";1abcdefgh',
        'password=";a ',
        'password="; a',
        "sk-ab'",
        "sk-ab'1 ",
        "sk-\\'",
        "token='a'b",
        "token='a'b ",
    ],
)
def test_long_hostile_lines_take_linear_time(unit: str) -> None:
    started = time.process_time()
    redact_line(unit * 20_000)
    assert time.process_time() - started < 20
