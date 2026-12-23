"""Flag values inside ``sh -c`` strings are matched as whole shell words.

Every value here is synthetic.
"""
from __future__ import annotations

import time

import pytest

from novafabric.capture.secrets import mask_secret_flag_values

M = "[REDACTED:secret-flag-value]"


def _shell(line: str) -> str:
    return mask_secret_flag_values(["sh", "-c", line])[2]


@pytest.mark.parametrize(
    ("line", "masked"),
    [
        ("tool --password '$ecretPw1' x", f"tool --password {M} x"),
        ("tool --password='-xyz' x", f"tool --password={M} x"),
        ("tool --password '-xyz' x", f"tool --password {M} x"),
        ("tool --password=abc'defgh' x", f"tool --password={M} x"),
        ('tool --password "a\\"bcdef" x', f"tool --password {M} x"),
        ("tool --password abc\\ defgh x", f"tool --password {M} x"),
        ("tool --password \\\n hunter2 x", f"tool --password \\\n {M} x"),
        ("tool --password $'hunter2' x", f"tool --password {M} x"),
        ('tool --password "$A"hunter2 x', f"tool --password {M} x"),
        ("ssh h 'tool --password abc' && echo ok", f"ssh h 'tool --password {M}' && echo ok"),
        ('ssh h "tool --password abc" && echo ok', f'ssh h "tool --password {M}" && echo ok'),
        (
            'ssh h "tool --password \\"abc def\\"" && echo ok',
            f'ssh h "tool --password {M}" && echo ok',
        ),
        ("# don't\ntool --password 'abc def' x", f"# don't\ntool --password {M} x"),
        ('tool --password "unterminated rest', f"tool --password {M}"),
        ('tool "--password=hun ter2" x', f'tool "--password={M}" x'),
        ("tool '--password=hun ter2' x", f"tool '--password={M}' x"),
        ('tool "--password=hun"ter2 x', f'tool "--password={M}" x'),
        ('tool "--password" hunter2 x', f'tool "--password" {M} x'),
        ("tool '--password' hunter2 x", f"tool '--password' {M} x"),
        ('tool --pass"word" hunter2 x', f'tool --pass"word" {M} x'),
        ('ssh h \'tool "--password=a b"\' && ok', f'ssh h \'tool "--password={M}"\' && ok'),
        ("sh -c '--password hunter2' x", f"sh -c '--password {M}' x"),
        ("tool --password ${PW:-hunter2} x", f"tool --password {M} x"),
        ("tool --password ${PW:-hun ter2} x", f"tool --password {M} x"),
        ('tool --password "${PW:-hunter2}" x', f"tool --password {M} x"),
        ("tool --password $(echo hunter2) x", f"tool --password {M} x"),
        ('tool --password "$(echo "hun ter2")" x', f"tool --password {M} x"),
        ("tool --password $(printf '%s' $(echo \")\")) x", f"tool --password {M} x"),
        ("tool --password `echo hunter2` x", f"tool --password {M} x"),
        ("tool --password=`echo hun ter2` x", f"tool --password={M} x"),
        ("echo `tool --password hunter2` && ok", f"echo `tool --password {M}` && ok"),
        ("echo $(tool --password hunter2) && ok", f"echo $(tool --password {M}) && ok"),
        ("tool --password $(unterminated hunter2", f"tool --password {M}"),
        ("tool --password [REDACTED]$(echo hunter2) x", f"tool --password {M} x"),
    ],
)
def test_the_whole_word_is_masked(line: str, masked: str) -> None:
    assert _shell(line) == masked


@pytest.mark.parametrize(
    "line",
    [
        'tool --password "$PASSWORD"',
        "tool --password $PASSWORD",
        "tool --password ${PASSWORD}",
        'tool --password "${PASSWORD}"',
        'tool --password="$PASSWORD"',
        'tool "--password=$PASSWORD"',
        'tool "--password" "$PASSWORD"',
        'tool "--password=" x',
        "tool --password -v",
        "tool --password --verbose",
        "tool --password '' x",
        f"tool --password {M} x",
        f"tool --password '{M}' x",
    ],
)
def test_references_flags_and_markers_are_left_alone(line: str) -> None:
    assert _shell(line) == line


def test_a_skipped_value_does_not_hide_a_later_flag() -> None:
    masked = _shell("echo 'see --password --help' && tool --password hunter2 'x'")
    assert "hunter2" not in masked


@pytest.mark.parametrize(
    "line",
    [
        '--password "' * 20_000,
        "--password " + '\\"' * 100_000,
        "--password " + "a'b'" * 50_000,
        "--password " + "-" * 200_000,
        "-" * 200_000,
        "echo '" + "--password $X " * 20_000 + "'",
        "--password " + "$(" * 100_000,
        "--password --$( " * 20_000,
        '"--password=' * 20_000,
        "--password=` " * 20_000,
        "--password ${ " * 20_000,
        '--password "$(' * 20_000,
        '"' + '\\' * 100_000 + " --password x",
        "--password [REDACTED$( " * 20_000,
    ],
    ids=[
        "quotes", "escapes", "segments", "dashes", "bare-dashes", "one-quoted",
        "substitutions", "flag-like-substitutions", "quoted-flags", "backticks", "braces",
        "quoted-substitutions", "backslashes", "marker-like-substitutions",
    ],
)
def test_long_input_does_not_backtrack(line: str) -> None:
    started = time.monotonic()
    _shell(line)
    assert time.monotonic() - started < 20
