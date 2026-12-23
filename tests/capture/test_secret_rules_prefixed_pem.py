"""A PEM private key printed with a short prefix on every line is still a key.

``cat -n``, ``grep -n`` and ``> `` quoting are the usual ways a key file ends up
in captured output. The key material here is synthetic.
"""
from __future__ import annotations

import json
import time

import pytest

from novafabric.capture.secrets import redact_secrets_in_text

_BEGIN = "-----BEGIN " + "PRIVATE KEY-----"
_END = "-----END " + "PRIVATE KEY-----"
_BODY = [f"MIIEvQ+{i}/AbCdEf+{i}/GhIjKl+{i}/MnOpQr+{i}/StUvWx+{i}/YzAbCd+{i}/" for i in range(3)]


def _cat_n(lines: list[str]) -> str:
    return "".join(f"{i:6d}\t{line}\n" for i, line in enumerate(lines, 1))


def _grep_n(lines: list[str]) -> str:
    return "".join(f"{i}:{line}\n" for i, line in enumerate(lines, 1))


def _prefixed(prefix: str) -> str:
    return "".join(f"{prefix}{line}\n" for line in [_BEGIN, *_BODY, _END])


@pytest.mark.parametrize(
    "text",
    [
        _cat_n([_BEGIN, *_BODY, _END]),
        _grep_n([_BEGIN, *_BODY, _END]),
        _prefixed("> "),
        _prefixed(">> "),
        _prefixed("# "),
        _prefixed("    | "),
        json.dumps({"out": _cat_n([_BEGIN, *_BODY, _END])}),
        _cat_n([_BEGIN, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC,00", "", *_BODY, _END]),
    ],
    ids=["cat-n", "grep-n", "quoted", "quoted-twice", "comment", "gutter", "json", "headers"],
)
def test_every_body_line_is_masked(text: str) -> None:
    redacted = redact_secrets_in_text(text)
    for line in _BODY:
        assert line not in redacted
    assert "[REDACTED:private-key]" in redacted


_STAMPS = [
    "2026-12-23T10:11:12Z ",
    "2026-12-23T10:11:12.123456+01:00 ",
    "2026-12-23 10:11:12,123 ",
    "[2026-12-23 10:11:12] ",
    "10:11:12.123 ",
]


@pytest.mark.parametrize(
    "text",
    [
        _prefixed("-"),
        _prefixed("+"),
        _prefixed("// "),
        _prefixed(" * "),
        _prefixed("; "),
        _prefixed(";; "),
        "".join(f"key.pem:{i}:{line}\n" for i, line in enumerate([_BEGIN, *_BODY, _END], 1)),
        _prefixed("/etc/ssl/private/key.pem:"),
        *[_prefixed(stamp) for stamp in _STAMPS],
        json.dumps({"out": _prefixed("key.pem:7:")}),
        _prefixed("-").replace(
            "\n", "\n-Proc-Type: 4,ENCRYPTED\n-DEK-Info: AES-256-CBC,00\n-\n", 1
        ),
        "".join(
            f"key.pem:{line}\n"
            for line in [_BEGIN, "Proc-Type: 4,ENCRYPTED", "", *_BODY, _END]
        ),
    ],
    ids=[
        "diff-removed", "diff-added", "slashes", "star", "semicolon", "semicolons",
        "grep-Hn", "grep-H", "iso", "iso-offset", "log", "bracketed", "time-only",
        "grep-Hn-json", "diff-headers", "grep-H-headers",
    ],
)
def test_diff_grep_comment_and_log_prefixes_are_masked(text: str) -> None:
    redacted = redact_secrets_in_text(text)
    for line in _BODY:
        assert line not in redacted
    assert "[REDACTED:private-key]" in redacted


@pytest.mark.parametrize(
    "unit",
    [
        "a:" * 100_000,
        "a" * 200_000 + ":",
        "2026-12-23 " * 20_000,
        "10:11:12 " * 20_000,
        "-" * 200_000,
        "//" * 100_000,
        ("x" * 200 + "\n") * 1_000,
        "k.pem:1:" * 25_000,
    ],
    ids=["colons", "long-name", "dates", "times", "dashes", "slashes", "lines", "repeated"],
)
def test_long_prefix_like_input_does_not_backtrack(unit: str) -> None:
    started = time.monotonic()
    redact_secrets_in_text(f"{_BEGIN}\n{unit}")
    assert time.monotonic() - started < 20


def test_prose_after_a_begin_line_is_not_a_key() -> None:
    prose = f"{_BEGIN}\n1. Open the file.\n> then paste it here\n"
    assert redact_secrets_in_text(prose) == prose
