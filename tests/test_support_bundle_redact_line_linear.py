"""The key-driven line rule redacts exactly what it did, in time linear in the line.

``_LINE_SECRET_RE`` used to be ``[key chars]*`` + deny fragment + ``[key chars]*``
+ separator. Python's ``re`` retried a run of key characters from every position
in it, so a single long run with no separator cost time quadratic in its length.
That rule runs on every log line of a support bundle and every string of a
redacted payload. The rewritten rule must
redact the same spans: the old pattern is kept here as the reference.
"""

from __future__ import annotations

import re
import time

import pytest

from novafabric.support_bundle._redact import (
    _DENY_FRAGMENTS,
    _LINE_SECRET_RE,
    REDACTED,
    redact_line,
)

#: The rule as it stood before the rewrite (ruleset v6), for the equivalence check.
_REFERENCE_RE = re.compile(
    r"""(
        [A-Za-z0-9_.\-]*
        (?:"""
    + _DENY_FRAGMENTS
    + r""")
        [A-Za-z0-9_.\-]*
        ["']?\s*[=:]\s*
    )(["']?)([^\s"',;]+)""",
    re.IGNORECASE | re.VERBOSE,
)


def _sub(pattern: re.Pattern[str], line: str) -> str:
    return pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", line)


#: Short lines, so the reference pattern stays fast on them.
_CASES = [
    "api_token=abc123",
    "API_TOKEN = abc123",
    "x.api-key: abc123 next=1",
    "my_secret_value_here='s3cr3t'",
    '"password": "hunter2", "user": "nova"',
    "dsn=postgres://db/nova;timeout=5",
    "keykeykey=v",
    "monkey=banana and donkey: kong",
    "token= spaced",
    "token=",
    "token",
    "tokens are fine here",
    "prefix-ab.cd_token_ef.gh: value,rest",
    "a token=1 b secret=2 c key=3",
    "__password=hunter2",
    "--credential=abc",
    "keyword: kept? keyword=redacted",
    "x=1;passwd=2;y=3",
    "  leading spaces key=1",
    "key=1key=2",
    "noise.noise.noise.no-sep.token",
    "ſecret=1 Key=2",  # non-ASCII letters that fold to ASCII under IGNORECASE
    "",
]


@pytest.mark.parametrize("line", _CASES)
def test_rewritten_rule_redacts_the_same_spans_as_the_reference(line: str) -> None:
    assert _sub(_LINE_SECRET_RE, line) == _sub(_REFERENCE_RE, line)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Bearer_cookie='a b'", f"Bearer_cookie='{REDACTED}'"),
        ("sessionKEY : 'quoted value'", f"sessionKEY : '{REDACTED}'"),
    ],
)
def test_a_quoted_value_with_a_space_is_redacted_to_its_closing_quote(
    line: str, expected: str
) -> None:
    # Where ruleset v8 differs from the reference on purpose: it stopped at the space.
    assert _sub(_LINE_SECRET_RE, line) == expected


def test_a_key_with_a_deny_fragment_still_has_its_value_redacted() -> None:
    assert redact_line("db.api_token: abc123 status=ok") == f"db.api_token: {REDACTED} status=ok"
    assert redact_line('{"password": "hunter2"}') == f'{{"password": "{REDACTED}"}}'


def test_a_word_with_no_separator_is_left_alone() -> None:
    line = "the token rotation finished; key material unchanged"
    assert redact_line(line) == line


@pytest.mark.parametrize(
    "run",
    [
        "0123456789abcdef" * 12_500,  # 200k-char hex dump, no deny fragment
        "key" * 66_667,  # 200k chars that are nothing but deny fragments
        "ab.cd" * 40_000,  # dotted identifier
    ],
)
def test_a_long_run_without_a_separator_is_redacted_in_linear_time(run: str) -> None:
    """The old rule took minutes on each of these; any linear scan takes milliseconds."""
    line = f"dump {run} end"
    started = time.perf_counter()
    out = redact_line(line)
    elapsed = time.perf_counter() - started
    assert out == line
    assert elapsed < 5.0, f"redact_line took {elapsed:.1f}s on a {len(line)}-char line"


def test_a_long_key_still_gets_its_value_redacted_quickly() -> None:
    key = "key" * 66_667
    started = time.perf_counter()
    out = redact_line(f"{key}=hunter2 tail")
    elapsed = time.perf_counter() - started
    assert out == f"{key}={REDACTED} tail"
    assert elapsed < 5.0
