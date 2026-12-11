"""The header rule redacts exactly what it did, in time linear in the line length.

``_HEADER_SECRET_RE`` used to match an optional ``(segment[_-])*`` prefix before
the header word, and ``re`` retried a long ``a_a_a_…`` run from every segment.
The prefix was written back unchanged, so the rule now starts at the header word.
The old pattern is kept here as the reference.
"""

from __future__ import annotations

import re
import time

import pytest

from novafabric.support_bundle._redact import _HEADER_SECRET_RE, REDACTED, redact_line

_REFERENCE_RE = re.compile(
    r"""(
        (?<![A-Za-z0-9])
        (?:[A-Za-z0-9]+[_-])*
        (?:authorization|set[_-]cookie|cookie)
        (?:
            (?:\\?["'])?\s*[:=]\s*
            | \\?["']\s*,\s*b?
        )
    )
    (?:(\\?["'])[^"'\\\r\n]*|[^\r\n]+)""",
    re.IGNORECASE | re.VERBOSE,
)


def _sub(pattern: re.Pattern[str], line: str) -> str:
    return pattern.sub(lambda m: f"{m.group(1)}{m.group(2) or ''}{REDACTED}", line)


_CASES = [
    "Authorization: Bearer abc.def",
    "X-Authorization: Basic Zm9vOmJhcg==",
    "HTTP_AUTHORIZATION=token",
    "proxy_authorization : x",
    "HTTP_COOKIE=a=1; b=2",
    "Set-Cookie: sid=abc; Path=/",
    "set_cookie='sid=abc' next=1",
    "reset-cookie: x",
    "my-set-cookie: x",
    "cookie_authorization: x",
    "authorization_cookie: x",
    "cookie_jar full, authorization: y",
    '"Authorization": "Bearer abc", "k": 1',
    '\\"Authorization\\": \\"Bearer abc\\"',
    "('authorization', 'Bearer abc'), ('cookie', b'sid=1')",
    "a_b_c_cookie: v",
    "a__cookie: v",
    "-cookie: v",
    "_cookie: v",
    "xcookie: v",
    "x1-2-cookie='v' cookie='w'",
    "authorization:",
    "authorization:   ",
    "no header here: cookie jar",
    "",
]


@pytest.mark.parametrize("line", _CASES)
def test_rewritten_rule_redacts_the_same_spans_as_the_reference(line: str) -> None:
    assert _sub(_HEADER_SECRET_RE, line) == _sub(_REFERENCE_RE, line)


@pytest.mark.parametrize("run", ["a_" * 100_000, "x-" * 100_000, "cookie_" * 30_000])
def test_a_long_segmented_run_is_redacted_in_linear_time(run: str) -> None:
    line = f"dump {run} end"
    started = time.perf_counter()
    out = redact_line(line)
    elapsed = time.perf_counter() - started
    assert out == line
    assert elapsed < 5.0, f"redact_line took {elapsed:.1f}s on a {len(line)}-char line"
