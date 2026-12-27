"""Secret forms that are written without the quoting the support-bundle rules expect.

The same rules mask what a support bundle holds and what a record that is kept holds, so
each form is read both ways. Every secret is a placeholder built from two pieces, so that
no scanner takes this file for a leak.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from novafabric.serve.audit import _safe_fields
from novafabric.support_bundle._redact import (
    REDACTED,
    mask_record_text,
    redact_line,
    redact_value,
)

_X = "Zq7kPm" + "9xRt2Lw8"
#: A backslash and an ``n`` as two characters, as a logger writes a line break.
_NL = "\\" + "n"
_SK = "s" + "k-"
#: An apostrophe as a shell writes one inside single quotes.
_SHELL_APOSTROPHE = "'\"'\"'"


def _assert_masked(text: str) -> None:
    for mask in (redact_line, mask_record_text):
        out = mask(text)
        assert _X not in out, f"{mask.__name__}: {out!r}"
        assert REDACTED in out
    assert _X not in str(redact_value({"message": text}))


@pytest.mark.parametrize(
    "text",
    [f"password=ab {_X}", f"password: ab {_X}", f"Bearer ab'{_X}"],
)
def test_a_short_first_part_does_not_keep_the_rest(text: str) -> None:
    _assert_masked(text)


@pytest.mark.parametrize(
    "text",
    [
        f"key is {_SK}ab'{_X}: rejected",
        f"{_SK}ab'{_X}=",
        f"{_SK}ab'{_X} => refused",
        f"{_SK}ab'cd'{_X}",
        f"{_SK}ab''{_X}",
        f"{_SK}ab{_SHELL_APOSTROPHE}{_X}",
        f"{_SK}ab'{_X}'ij'kl",
        f"'{_SK}'{_X}: rejected",
    ],
)
def test_the_rest_of_a_key_split_by_apostrophes_is_masked(text: str) -> None:
    _assert_masked(text)
    assert "ij'kl" not in redact_line(text)


@pytest.mark.parametrize("name", ["api_token", "password"])
def test_a_name_after_a_split_key_goes_with_its_line(name: str) -> None:
    for text in (f"{_SK}ab'12345678'{name}={_X}",):
        _assert_masked(text)
        assert redact_line(text) == REDACTED
    # ``sk-ab'`` before a name with a value of its own is no split key: the name rules read it.
    text = f"{_SK}ab'{name}: {_X}"
    _assert_masked(text)
    assert name in redact_line(text)


@pytest.mark.parametrize(
    "text",
    [
        "a key starts with 'sk-' and is long",
        "prefix = 'sk-' + generated",
        "the task-'collector' step",
        "if value.startswith('sk-') or value == 'none':",
        "('sk-', 'pk-', 'rk-')",
        "'sk-''sk-''sk-'",
        "--prefix 'sk-'environment=prod",
        "see 'sk-'configuration: default",
    ],
)
def test_text_that_only_looks_like_a_split_key_is_unchanged(text: str) -> None:
    assert redact_line(text) == text


@pytest.mark.parametrize(
    "text",
    [
        f"x{_NL}Cookie: sid={_X}",
        f"x{_NL}Authorization: Token {_X}",
        f"x{_NL}--token {_X}",
    ],
)
def test_a_secret_after_a_written_line_break_is_masked(text: str) -> None:
    _assert_masked(text)


def test_the_guide_says_a_value_joined_to_its_name_is_not_covered() -> None:
    guide = Path(__file__).resolve().parents[1] / "docs" / "cli-reference.md"
    text = " ".join(guide.read_text(encoding="utf-8").split())
    assert "a value written right after its name with nothing between them" in text


@pytest.mark.parametrize(
    "text",
    [
        f'password=";{_X}"',
        f"password=';{_X}'",
        f'password=";{_X}',
    ],
)
def test_a_quoted_value_that_starts_with_a_semicolon_is_masked(text: str) -> None:
    _assert_masked(text)


@pytest.mark.parametrize(
    "text",
    [
        f'GET /x?token="\'{_X}" HTTP/1.1',
        f"GET /x?token='\"{_X}' HTTP/1.1",
        f'GET /x?a=1&token="\'{_X}"&b=2',
        f'password="\'{_X}"',
        f'{{"token": "\'{_X}"}}',
        f'GET /x?token="ab\'{_X}" HTTP/1.1',
        f"GET /x?token='ab'{_X}' HTTP/1.1",
        f"GET /x?token=ab/{_X}",
        f"token: ab/{_X}",
        f"--token ab/{_X}",
    ],
)
def test_a_quoted_or_slashed_token_is_masked(text: str) -> None:
    _assert_masked(text)


@pytest.mark.parametrize(
    "text",
    [
        'token="\'" + value',
        "print(\"token='\" + token + \"'\")",
    ],
)
def test_code_that_builds_a_quote_is_unchanged(text: str) -> None:
    assert redact_line(text) == text


_CAMEL_NAMES = [
    "accessToken",
    "refreshToken",
    "idToken",
    "clientSecret",
    "xApiKey",
    "secretAccessKey",
    "userPassword",
    "sessionCookie",
    "dbPass",
    "smtpPass",
    "basicAuth",
    "proxyAuth",
    "APIToken",
]


@pytest.mark.parametrize("name", _CAMEL_NAMES)
def test_a_camel_case_name_hides_its_value_in_an_audit_record(name: str) -> None:
    assert _safe_fields({name: _X}) == {name: REDACTED}
    assert redact_value({name: _X}) == {name: REDACTED}


@pytest.mark.parametrize(
    "name",
    ["tokenId", "maxTokens", "secretName", "keyPath", "bypass", "compass", "insecureNoAuth"],
)
def test_a_camel_case_name_of_something_else_keeps_its_value(name: str) -> None:
    assert _safe_fields({name: "visible"}) == {name: "visible"}


@pytest.mark.parametrize(
    "unit",
    [f"{_SK}a'", f"{_SK}ab'cd'ef'", f"'{_SK}", "token=\"'", "token='\"ab ", "x-" + _SK + "ab''"],
)
def test_the_new_forms_are_read_in_linear_time(unit: str) -> None:
    line = unit * (200_000 // len(unit))
    started = time.perf_counter()
    redact_line(line)
    assert time.perf_counter() - started < 5.0


@pytest.mark.parametrize("unit", ["aA", "tokenA", "a" * 30 + "Token"])
def test_a_long_key_is_checked_in_linear_time(unit: str) -> None:
    key = unit * (200_000 // len(unit))
    started = time.perf_counter()
    _safe_fields({key: ""})
    assert time.perf_counter() - started < 5.0
