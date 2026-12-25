"""The key-driven line rule redacts exactly what it did, in time linear in the line.

``_LINE_SECRET_RE`` used to be ``[key chars]*`` + deny fragment + ``[key chars]*``
+ separator. Python's ``re`` retried a run of key characters from every position
in it, so a single long run with no separator cost time quadratic in its length.
That rule runs on every log line of a support bundle and every string of a
redacted payload. The rewritten rule must
redact the same spans: the old pattern is kept here as the reference.
"""

from __future__ import annotations

import random
import re
import time

import pytest

from novafabric.support_bundle._redact import (
    _DENY_FRAGMENTS,
    _FLAG_VALUE_RE,
    _LINE_SECRET_RE,
    _NESTED_VALUE_RE,
    _SECRET_FLAG_RE,
    REDACTED,
    _flag_value_spans,
    _has_prefixed_pem_end,
    _value_ends,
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


def _cpu(line: str) -> float:
    """The CPU time of one :func:`redact_line`, the best of three: other load does not count."""
    best = float("inf")
    for _ in range(3):
        started = time.process_time()
        redact_line(line)
        best = min(best, time.process_time() - started)
    return best


@pytest.mark.parametrize(
    "unit", ["user[password]=", "a[token]=", "x[code]=", "user[password]=a'", "a[pwd]=:"]
)
def test_names_in_one_long_value_are_read_in_linear_time(unit: str) -> None:
    """A value refused by its name does not end the search inside it."""
    small, big = ((unit * n)[:n] for n in (4_000, 16_000))
    base = _cpu(small)
    # Four times the text: about 4 times the work, a square about 16 times.
    assert _cpu(big) < 9 * base + 0.05


#: What a value may hold or end at, for the comparison below.
_PIECES = [
    "a[password]=", "a[code]=", "x", "secret", "token", "'", '"', "=", ":", " ", "&", "#",
    "\\", "u0026", "\\u0026", ",", "\n", "\t",
]


def test_the_end_of_a_value_is_where_the_value_pattern_ends_it() -> None:
    rng = random.Random(20261225)
    for _ in range(4_000):
        line = "".join(rng.choice(_PIECES) for _ in range(rng.randrange(1, 40)))
        end = _value_ends(line)
        # Ascending, and asked for every place, as the search for names does.
        for start in range(len(line) + 1):
            found = _NESTED_VALUE_RE.match(line, start)
            assert end(start) == (found.end() if found else start), (line, start)


#: The end-of-key check as it stood: searched from every place of a line, so a long
#: line without the marker cost the square of its length.
_REFERENCE_END_RE = re.compile(r"\S.*-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
_END_PIECES = [
    "-----END ", "PRIVATE KEY", " BLOCK", "-----", "-", " ", "\t", "x", "RSA ", "END ",
    "\u3000",
]


def test_a_prefixed_end_of_key_is_found_where_it_was() -> None:
    rng = random.Random(20261225)
    for _ in range(20_000):
        line = "".join(rng.choice(_END_PIECES) for _ in range(rng.randrange(0, 12)))
        assert _has_prefixed_pem_end(line) == bool(_REFERENCE_END_RE.search(line)), repr(line)


def test_a_long_line_before_a_broken_end_of_key_is_read_in_linear_time() -> None:
    small, big = ("x" * n + "\nPRIVATE KEY -----END " for n in (10_000, 40_000))
    base = _cpu(small)
    assert _cpu(big) < 9 * base + 0.05


_FLAG_PIECES = [
    "--token", "--secret", "-key", "--api-key", " ", "  ", "\t", "'", '"', ",", ";", ":", "=",
    "abcd", "ab", "x", "-", "[", "<", "\\", "\n", "password", "token", "'token: ", "--", "&",
]


def test_every_flag_value_a_match_at_the_flag_finds_is_found() -> None:
    """The reference reads the rest of the text again at every flag, so it is quadratic."""
    rng = random.Random(20261225)
    found = 0
    for _ in range(40_000):
        text = "".join(rng.choice(_FLAG_PIECES) for _ in range(rng.randrange(2, 16)))
        expected = []
        for flag in _SECRET_FLAG_RE.finditer(text):
            if match := _FLAG_VALUE_RE.match(text, flag.start()):
                expected.append((max(match.end(1), match.end(2)), match.end()))
        spans = _flag_value_spans(text)
        for start, end in expected:
            assert any(a == start and b >= end for a, b in spans), (text, spans, expected)
        # More only where an apostrophe is: it stands for a shorter reading of the pattern.
        assert all(span in expected or "'" in text[slice(*span)] for span in spans), repr(text)
        found += len(expected)
    assert found > 1_000, found
