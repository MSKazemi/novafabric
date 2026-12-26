"""The secret scanner's memory and work do not grow with the size of the text.

A text over ``_SCAN_SMALL_CHARS`` is scanned in pieces cut after whitespace, each with a
bounded number of control sequences. A piece that cannot be cut inside the limits is not
passed on unscanned: it is replaced whole by a ``scan-limit`` marker.

The cut logic is tested with the limits made small, against the whole-text scan; the
real limits are tested by size, on texts that are cheap to refuse.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import random
import re
import signal
import string
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import novafabric.capture.secrets as secrets
from novafabric.capture.secrets import (
    _RULES,
    redact_json_strings,
    redact_secrets_in_text,
    scan_text_rule_ids,
)

MARKER = "[REDACTED:scan-limit]"
RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
ALNUM = string.ascii_letters + string.digits


@pytest.fixture
def small_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Limits small enough for a few KB of text to be cut into many pieces."""
    monkeypatch.setattr(secrets, "_SCAN_PIECE_CHARS", 1024)
    monkeypatch.setattr(secrets, "_SCAN_SEQUENCE_CAP", 20)
    monkeypatch.setattr(secrets, "_SCAN_SEQUENCE_HARD", 40)
    monkeypatch.setattr(secrets, "_SCAN_SMALL_CHARS", 40)
    monkeypatch.setattr(secrets, "_SCAN_RUN_CHARS", 4096)
    monkeypatch.setattr(secrets, "_SCAN_OVERLAP_CHARS", 128)


def _whole(text: str) -> str:
    return secrets._redact_piece(text, _RULES, lambda _id: "mask")


def _secrets(rng: random.Random) -> list[tuple[str, str]]:
    """``(text, what must not survive)`` for secrets of several rules."""

    def draw(n: int, chars: str = ALNUM) -> str:
        return "".join(rng.choice(chars) for _ in range(n))

    password = "Pz" + draw(14)
    aws = draw(40, ALNUM + "/+")
    key = "ghp_" + draw(36)
    ant = "sk-ant-api03-" + draw(40)
    return [
        (key, key),
        (ant, ant),
        (f"postgresql://svc:{password}@db.example/x", password),
        (f"AWS_SECRET_ACCESS_KEY={aws}", aws),
        (f"aws_secret_access_key =\n    {aws}", aws),
        (f"[{ant[:20]}\x1b[0m{ant[20:]}]", ant[20:]),
        (f"{key[:9]}\x1b[1;36m{key[9:]}", key[9:]),
        (f"{ant}\x1b[0mhttps://svc:{password}@db.example/x", password),
        (f"{ant}\x1b[0mAWS_SECRET_ACCESS_KEY={aws}", aws),
    ]


def _soup(rng: random.Random, size: int) -> tuple[str, list[str]]:
    sequences = ["\x1b[0m", "\x1b[1;31m", "\x1b[K", "\x1b]0;t\x07", "\\u001b[32m", "\x1b(B", "\\\n"]
    words = ["alpha", "beta", "-", "=", "ok", "line", "x" * 30, "{", '"k":', "\x1b[1C"]
    parts: list[str] = []
    planted: list[str] = []
    length = 0
    while length < size:
        roll = rng.random()
        if roll < 0.04:
            text, secret = rng.choice(_secrets(rng))
            planted.append(secret)
            piece = f" {text} "
        elif roll < 0.5:
            piece = rng.choice(sequences)
        else:
            piece = rng.choice(words)
        parts.append(piece)
        length += len(piece) + 1
        parts.append(rng.choice([" ", " ", "\n", "", "\t"]))
    return "".join(parts), planted


# -- the cut: same result as the whole text -------------------------------------


@pytest.mark.parametrize("seed", range(12))
def test_pieces_give_the_result_of_the_whole_text(small_limits: None, seed: int) -> None:
    rng = random.Random(seed)
    text, _ = _soup(rng, 12_000)
    pieces = list(secrets._pieces(text))
    assert len(pieces) > 5  # not a vacuous comparison
    assert not any(over for _, _, over in pieces)
    assert redact_secrets_in_text(text) == _whole(text)
    # The findings: every one of the whole text is found, and a piece without a
    # sequence may report a match inside another one (as a text without any does).
    whole = {_key(m) for m in secrets._piece_matches(text, _RULES)}
    cut = {_key(m) for m in secrets._matches(text, _RULES)}
    assert whole <= cut
    spans = [(start, end) for start, end, _ in whole]
    for start, end, _id in cut - whole:
        assert any(a <= start and end <= b for a, b in spans), (start, end, _id)


def _key(match: tuple[int, int, dict[str, object], str]) -> tuple[int, int, str]:
    return match[0], match[1], str(match[2]["id"])


@pytest.mark.parametrize("seed", range(12))
def test_every_planted_secret_is_redacted_across_pieces(small_limits: None, seed: int) -> None:
    rng = random.Random(100 + seed)
    text, planted = _soup(rng, 12_000)
    assert len(list(secrets._pieces(text))) > 5
    out = redact_secrets_in_text(text)
    assert planted
    for secret in planted:
        assert secret not in out
    # Ids too, in the order of the pack.
    ids = scan_text_rule_ids(text)
    assert ids == [i for i in (str(r["id"]) for r in _RULES) if i in set(ids)]


def test_the_ids_of_pieces_are_those_of_the_whole_text(small_limits: None) -> None:
    rng = random.Random(5)
    text, _ = _soup(rng, 12_000)
    # A rule that yields is not reported where a more specific one masks the value.
    whole = [
        str(rule["id"])
        for rule in _RULES
        if (
            rule["pattern"].search(text)
            or next(secrets._view_spans(rule, secrets.View(text)), None) is not None
        )
        # A rule that yields is reported only for what no other rule names.
        and (not rule.get("yields") or f"[REDACTED:{rule['id']}]" in _whole(text))
    ]
    assert scan_text_rule_ids(text) == whole


def test_a_key_name_stays_with_a_value_on_the_other_side_of_a_cut(small_limits: None) -> None:
    aws = "Ab3dEf6hIj" * 4
    for gap in range(900, 1100, 7):
        text = ("w " * (gap // 2)) + "aws_secret_access_key =\n      " + aws + " tail " * 300
        out = redact_secrets_in_text(text)
        assert aws not in out, gap
        assert out == _whole(text), gap


# -- the pieces tile the text, inside the limits ----------------------------------


@pytest.mark.parametrize("seed", range(6))
def test_pieces_tile_the_text_and_hold_to_the_limits(small_limits: None, seed: int) -> None:
    rng = random.Random(200 + seed)
    unit = rng.choice(["a\x1b[m", "a\x1b[m ", "ab \x1b[0m", "\x01 ", "\x1b[m", "w\x1b[m\n"])
    text = unit * rng.randrange(500, 3000) + " tail " + "z" * rng.randrange(0, 3000)
    covered = 0
    for start, end, over in secrets._pieces(text):
        assert start == covered and end > start
        covered = end
        if not over:
            limit = secrets.sequence_limit(text, start, end, secrets._SCAN_SEQUENCE_HARD)
            assert limit is None
            if end - start > secrets._SCAN_RUN_CHARS:
                assert secrets.sequence_limit(text, start, end, 0) is None
    assert covered == len(text)


@pytest.mark.parametrize("seed", range(6))
def test_pieces_tile_a_text_with_refused_gaps(small_limits: None, seed: int) -> None:
    rng = random.Random(900 + seed)
    unit = rng.choice(["a\x1b[m ", "word ", "ab \x1b[0m\n"])
    parts = []
    for _ in range(rng.randrange(2, 5)):
        parts.append(unit * rng.randrange(0, 700))
        parts.append("aws_secret_access_key" + rng.choice([" ", "\n", "=", '"']) * (BOUND + rng.randrange(1, 600)))
        parts.append(AWS_VALUE + rng.choice([" ", "\n", ""]))
    text = "".join(parts) + unit * rng.randrange(0, 700)
    covered = 0
    refused = 0
    for start, end, over in secrets._pieces(text):
        assert start == covered and end > start
        covered = end
        if over and secrets._aws_long_gap().search(text, max(0, start - 21), end):
            refused += 1
    assert covered == len(text) and refused >= 2
    assert AWS_VALUE not in redact_secrets_in_text(text)


def test_a_text_up_to_the_small_limit_is_one_piece() -> None:
    text = "\x01" * secrets._SCAN_SMALL_CHARS
    assert list(secrets._pieces(text)) == [(0, len(text), False)]
    assert secrets.sequence_limit(text, 0, len(text), secrets._SCAN_SEQUENCE_HARD) is None


# -- the limit: what is not scanned is not passed on ------------------------------


def _dense_run() -> str:
    return "a\x1b[m" * 100


def test_a_dense_run_over_the_limit_is_replaced_not_passed_on(small_limits: None) -> None:
    key = "ghp_" + "Qw3rTy5uIo7pAs9dFg1hJk3lZx5cVb7nMq9w"
    inside = key[:9] + "\x1b[0m" + key[9:]
    text = "start " + _dense_run() + inside + _dense_run() + " end ghp_" + key[4:]
    out = redact_secrets_in_text(text)
    assert key[9:] not in out and key[4:] not in out
    assert MARKER in out
    assert out.startswith("start ") and "[REDACTED:github-token]" in out.rsplit(MARKER, 1)[1]
    assert scan_text_rule_ids(text)[-1] == "scan-limit"
    assert "scan-limit" in {str(m[2]["id"]) for m in secrets._matches(text, _RULES)}


def test_the_limit_is_what_hides_the_secret_not_the_rules(
    small_limits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control: with the limit lifted the same text is cleaned by the rules."""
    key = "ghp_" + "Qw3rTy5uIo7pAs9dFg1hJk3lZx5cVb7nMq9w"
    text = _dense_run() + key[:9] + "\x1b[0m" + key[9:] + _dense_run()
    capped = redact_secrets_in_text(text)
    assert MARKER in capped and key[9:] not in capped
    monkeypatch.setattr(secrets, "_SCAN_SEQUENCE_HARD", 10**9)
    monkeypatch.setattr(secrets, "_SCAN_SEQUENCE_CAP", 10**9)
    monkeypatch.setattr(secrets, "_SCAN_SMALL_CHARS", 10**9)
    lifted = redact_secrets_in_text(text)
    assert MARKER not in lifted
    assert "[REDACTED:github-token]" in lifted and key[9:] not in lifted


@pytest.mark.parametrize("strategy", ["mask", "hash", "drop"])
def test_every_strategy_replaces_a_refused_piece(small_limits: None, strategy: str) -> None:
    secret = "ghp_" + "Qw3rTy5uIo7pAs9dFg1hJk3lZx5cVb7nMq9w"
    text = _dense_run() + secret + " ok"
    out = secrets._redact(text, _RULES, lambda _id: strategy)
    assert secret not in out and "a\x1b[m" not in out
    assert out.endswith(" ok") or strategy == "drop"
    if strategy == "mask":
        assert out.startswith(MARKER)
    if strategy == "hash":
        assert out.startswith("[REDACTED:scan-limit:sha256:")


def test_a_long_run_with_a_sequence_is_replaced_and_without_one_is_scanned(
    small_limits: None,
) -> None:
    key = "ghp_" + "Qw3rTy5uIo7pAs9dFg1hJk3lZx5cVb7nMq9w"
    filler = "q" * (secrets._SCAN_RUN_CHARS + 500)
    with_sequence = "x " + filler + "\x1b[m" + filler + " " + key
    without = "x " + filler + " " + key
    assert MARKER in redact_secrets_in_text(with_sequence)
    out = redact_secrets_in_text(without)
    assert MARKER not in out and key[4:] not in out and "[REDACTED:github-token]" in out


def test_a_refused_piece_is_reported_as_a_finding(
    small_limits: None, tmp_path: Path
) -> None:
    scanner = secrets.SecretScannerV0(tmp_path, RUN_ID)
    text = "ok " + _dense_run() + " ok"
    findings = scanner._text_findings(text, "output-artifact", "outputs/x.log")
    assert [f["rule_id"] for f in findings] == ["scan-limit"]
    assert findings[0]["byte_offset"] == 3
    assert findings[0]["byte_length"] == len(_dense_run().encode())
    assert findings[0]["replacement"] == MARKER
    assert scanner._redact_text(text) == f"ok {MARKER} ok"


def test_json_strings_are_bounded_too(small_limits: None) -> None:
    secret = "ghp_" + "Qw3rTy5uIo7pAs9dFg1hJk3lZx5cVb7nMq9w"
    value = {"out": _dense_run() + secret, "n": 1}
    out = redact_json_strings(value)
    assert secret not in json.dumps(out)
    assert MARKER in out["out"] and out["n"] == 1


# -- the real limits ---------------------------------------------------------------


def test_the_limits_keep_a_dense_piece_near_what_was_measured() -> None:
    # About 240 bytes per sequence at worst (measured): the cap fixes the most one
    # piece may keep, whatever the text.
    assert secrets._SCAN_SEQUENCE_HARD * 240 <= 32 * 1024 * 1024
    assert secrets._SCAN_SMALL_CHARS <= secrets._SCAN_SEQUENCE_HARD
    assert secrets._SCAN_PIECE_CHARS * 4 <= 8 * 1024 * 1024  # bytes of one copy, worst case


def test_the_documented_limits_are_the_real_ones() -> None:
    doc = (Path(__file__).parents[2] / "docs/architecture/run-capsule.md").read_text(encoding="utf-8")
    section = doc[doc.index("### Size limits") : doc.index("## Capsules written inside")]
    assert secrets._SCAN_SMALL_CHARS == 128_000 and "128 000 characters" in section
    assert secrets._SCAN_PIECE_CHARS == 1 << 20 and "1 Mi characters" in section
    assert secrets._SCAN_SEQUENCE_CAP == 64_000 and "64 000" in section
    assert secrets._SCAN_SEQUENCE_HARD == 128_000 and "more than 128 000 control sequences" in section
    assert secrets._SCAN_RUN_CHARS == 4 << 20 and "4 Mi" in section
    assert secrets._GAP_MAX == 4096 and "more than 4096 characters" in section
    assert "[REDACTED:scan-limit]" in section and secrets._SCAN_LIMIT_ID == "scan-limit"


# -- the gap between an AWS key name and its value ----------------------------------

AWS_VALUE = "Ab3dEf6hI/" * 4  # 40 characters, with a `/`: no other rule takes it
NAME = "AWS_SECRET_ACCESS_KEY"
BOUND = secrets._GAP_MAX


@pytest.mark.parametrize("filler", [" ", "\n", "\t", "\r\n", " \n"])
@pytest.mark.parametrize("gap", [BOUND - 1, BOUND, BOUND + 1, BOUND + 2, 20_000])
def test_a_gap_up_to_the_bound_is_matched_and_a_longer_one_is_refused(
    filler: str, gap: int
) -> None:
    """Small text, so no cut is involved: a bound that only stopped matching would leak here."""
    text = f"export {NAME}" + (filler * gap)[:gap] + AWS_VALUE + " tail\n"
    out = redact_secrets_in_text(text)
    assert AWS_VALUE not in out and "Ab3dEf6hI" not in out
    assert out.startswith(f"export {NAME}") and out.endswith(" tail\n")
    if gap <= BOUND:
        assert "[REDACTED:aws-secret-access-key]" in out and MARKER not in out
    else:
        assert MARKER in out and "[REDACTED:aws-secret-access-key]" not in out
    assert scan_text_rule_ids(text)[-1:] == (["scan-limit"] if gap > BOUND else ["aws-secret-access-key"])


LONG = BOUND + 904  # 5000: well over the bound


@pytest.mark.parametrize(
    "text",
    [
        NAME + " " * LONG + NAME + " " * LONG + AWS_VALUE,
        (NAME + " " * LONG) * 3 + AWS_VALUE,
        (NAME + " " * LONG) * 12 + AWS_VALUE,
        NAME + "=" * LONG + NAME + "=" * LONG + AWS_VALUE,
        NAME + " " * LONG + "x" + " " * LONG + NAME + " " * LONG + AWS_VALUE,
        NAME + " " * LONG + "foo" + NAME + " " * LONG + AWS_VALUE,  # a name inside the refused word
        NAME + " " * LONG + NAME + "=" + AWS_VALUE,
        NAME + "\n" * LONG + NAME + "\t" * LONG + "aws_secret_key" + ":" * LONG + " " + AWS_VALUE,
        NAME + " " * LONG + "\x1b[0m" + NAME + " " * LONG + AWS_VALUE,
        NAME + " " * LONG + NAME + " " * 10 + AWS_VALUE,  # the second gap is within the bound
    ],
    ids=["two", "three", "twelve", "equals", "word between", "inside a word", "second plain", "mixed",
         "sequence between", "second short"],
)
def test_a_refused_gap_does_not_hide_the_next_key_name(text: str) -> None:
    """The word after a refused gap may be a key name: its own gap and value are still looked at."""
    out = redact_secrets_in_text(text)
    assert AWS_VALUE not in out and "Ab3dEf6hI" not in out
    assert out.count(NAME) <= text.count(NAME)


@pytest.mark.parametrize("gap", [BOUND - 1, BOUND, BOUND + 1, LONG])
@pytest.mark.parametrize(
    "name",
    [
        "AWS_SECRET\x1b[0m_ACCESS_KEY",
        "AWS_SECRET_ACCESS\x1b[1;31m_KEY",
        "A\x1b[0mWS_SECRET_ACCESS_KEY",
        "AWS_SECRET_ACCESS_KE\x1b[0mY",
        "aws\\u001b[0m_secret_key",
        "secret\x1b]0;a b\x07_access_key",
        "AWS\x1b[0m_SECRET\x1b[0m_ACCESS\x1b[0m_KEY\x1b[0m",
    ],
)
@pytest.mark.parametrize("separator", ["", "="])
def test_a_key_name_split_by_a_control_sequence_with_any_gap_does_not_keep_the_value(
    name: str, gap: int, separator: str
) -> None:
    """The refusal reads the name the way the pattern does, through the sequences."""
    text = name + separator + " " * gap + AWS_VALUE + " tail"
    out = redact_secrets_in_text(text)
    assert "Ab3dEf6hI" not in out, (name, gap, separator)


def test_a_sequence_inside_the_word_after_a_refused_gap_does_not_end_it() -> None:
    """A sequence may hold a space; what follows it is still the value."""
    text = NAME + " " * LONG + AWS_VALUE[:20] + "\x1b]0;a b\x07" + AWS_VALUE[20:] + " tail"
    out = redact_secrets_in_text(text)
    assert AWS_VALUE[20:] not in out and out.endswith(" tail")


def test_a_refused_word_stops_before_the_next_key_name() -> None:
    text = "start " + (NAME + " " * LONG) * 4 + "word end"
    assert len([p for p in secrets._pieces(text) if p[2]]) == 4
    assert redact_secrets_in_text(text) == f"start {(NAME + MARKER) * 4} end"
    glued = NAME + " " * LONG + "foo" + NAME + "=" + AWS_VALUE
    assert redact_secrets_in_text(glued) == f"{NAME}{MARKER}{NAME}=[REDACTED:aws-secret-access-key]"


def test_the_pattern_itself_does_not_reach_over_the_bound() -> None:
    """A match is at most about six bounds long, so the overlap of a cut always holds it."""
    pattern = re.compile(secrets._AWS_SECRET)
    for filler in (" ", "\n"):
        assert pattern.search(NAME + filler * BOUND + AWS_VALUE) is not None
        assert pattern.search(NAME + filler * (BOUND + 1) + AWS_VALUE) is None
    assert pattern.search(NAME + "=" * (BOUND + 1) + AWS_VALUE) is None
    # The bound is on the whole gap: this one is the refusal's (_aws_long_gap).
    assert pattern.search(NAME + " " * BOUND + "=" + AWS_VALUE) is None
    assert pattern.search(NAME + "\\n" * BOUND + AWS_VALUE) is not None  # two characters each
    assert pattern.search(NAME + "\\n" * (BOUND + 1) + AWS_VALUE) is None
    assert pattern.search(NAME + "\\u003e" * BOUND + AWS_VALUE) is not None  # six each
    assert pattern.search(NAME + "\\u003e" * (BOUND + 1) + AWS_VALUE) is None
    assert 6 * BOUND + 100 < secrets._SCAN_OVERLAP_CHARS


@pytest.mark.parametrize("escape", ["\\n", "\\r\\n", "\\t", "\\\\n", "\\n  ", "\\u003e", "\\\\u003D "])
def test_an_escaped_gap_character_is_part_of_the_gap(escape: str) -> None:
    for repeat in (1, 3, LONG):
        for sign in ("", "=", ":"):
            text = f"{NAME}{sign}{escape * repeat}{AWS_VALUE} tail"
            out = redact_secrets_in_text(text)
            assert AWS_VALUE not in out and out.endswith("] tail"), (repeat, sign)


def test_a_value_after_a_backslash_may_start_with_the_letter_of_an_escape() -> None:
    """It is matched; its first letter reads as the escape's and stays, the 39 others go."""
    value = "n" + AWS_VALUE[1:]
    assert redact_secrets_in_text(f"{NAME}=\\{value} tail") == (
        f"{NAME}=\\n[REDACTED:aws-secret-access-key] tail"
    )


def test_no_mix_of_gap_characters_keeps_the_value() -> None:
    """Every gap of up to three of them, and longer ones drawn at random around the bound."""
    chars = " \t\n\r\\\"'`:=,-|>*"
    gaps = ["".join(g) for n in (1, 2, 3) for g in itertools.product(chars, repeat=n)]
    rng = random.Random(12)
    for size in (10, 100, BOUND - 1, BOUND, BOUND + 1, BOUND + 50):
        gaps += ["".join(rng.choice(chars) for _ in range(size)) for _ in range(20)]
    for gap in gaps:
        text = f"x {NAME}{gap}{AWS_VALUE} tail"
        out = redact_secrets_in_text(text)
        if set(gap) == {"-"}:
            assert out == text, repr(gap)  # one identifier
        elif len(gap) <= BOUND:
            assert out == f"x {NAME}{gap}[REDACTED:aws-secret-access-key] tail", repr(gap[:40])
        else:
            # A backslash and a newline count as one: such a gap may still be in the bound.
            assert AWS_VALUE not in out and out.endswith("] tail"), repr(gap[:40])


@pytest.mark.parametrize("separator", ["=", ":", '"', "\\", ", ", "- "])
def test_a_gap_of_the_other_characters_is_refused_too(separator: str) -> None:
    for text in (
        f"{NAME}" + separator * (BOUND + 1) + AWS_VALUE + "\n",
        f"{NAME}=" + " " * 3000 + separator * 1500 + AWS_VALUE + "\n",  # 4501 in all
    ):
        out = redact_secrets_in_text(text)
        assert AWS_VALUE not in out and MARKER in out, repr(text[:60])


def test_a_gap_made_longer_by_a_control_sequence_is_refused() -> None:
    """The sequences count: a view without them would read the gap as short."""
    for sequence in ("\x1b[0m", "\\u001b[1;31m", "\x1b]0;t\x07"):
        half = " " * (BOUND // 2 + 100)
        text = NAME + half + sequence + half + AWS_VALUE + " tail"
        out = redact_secrets_in_text(text)
        assert AWS_VALUE not in out, repr(sequence)


@pytest.mark.parametrize(
    "text",
    [
        NAME + "=\x1b[32m" + AWS_VALUE,
        NAME + "\x1b[0m=" + AWS_VALUE,
        "AWS_SECRET\x1b[0m_ACCESS_KEY=" + AWS_VALUE,
        NAME + " \x1b[0m " + AWS_VALUE,
        NAME + "\x1b[0m " + AWS_VALUE,
        NAME + " " * 1000 + "\x1b[0m" + " " * 1000 + AWS_VALUE,
        NAME + "\\u001b[0m = " + AWS_VALUE,
    ],
    ids=["after =", "before =", "in the name", "between spaces", "after the name", "long gap", "written"],
)
def test_a_sequence_in_the_key_name_or_the_gap_does_not_keep_the_value(text: str) -> None:
    """A removal anywhere in the match involves it, not only one next to the value."""
    out = redact_secrets_in_text(text)
    assert AWS_VALUE not in out and "Ab3dEf6hI" not in out
    assert "[REDACTED:aws-secret-access-key]" in out
    assert scan_text_rule_ids(text) == ["aws-secret-access-key"]


def test_the_value_after_a_refused_gap_is_not_the_only_thing_lost() -> None:
    text = "before " + NAME + " " * (BOUND + 5) + "word and more\nnext line"
    assert redact_secrets_in_text(text) == f"before {NAME}{MARKER} and more\nnext line"


def test_two_names_each_with_a_long_gap_are_each_refused() -> None:
    text = (f"{NAME}" + " " * 5000 + AWS_VALUE + "\nok\n") * 3
    out = redact_secrets_in_text(text)
    assert out == (f"{NAME}{MARKER}\nok\n") * 3


@pytest.mark.parametrize("gap", [100, BOUND, BOUND + 1, 20_000, 70_000])
def test_a_gap_across_a_cut_leaks_nothing(monkeypatch: pytest.MonkeyPatch, gap: int) -> None:
    """The key name before the cut, the value after it, the cut inside the gap."""
    monkeypatch.setattr(secrets, "_SCAN_PIECE_CHARS", 1 << 16)
    monkeypatch.setattr(secrets, "_SCAN_SEQUENCE_CAP", 64_000)
    monkeypatch.setattr(secrets, "_SCAN_SMALL_CHARS", 1 << 15)
    fill = "log line number five with some ordinary words in it\n"
    cut = 1 << 16
    for offset in range(cut - gap - 30, cut + 30, max(1, (gap + 60) // 8)):
        before = (fill * (max(offset, 0) // len(fill) + 1))[: max(offset, 0)]
        text = before + NAME + " " * gap + AWS_VALUE + "\n" + fill * 400
        pieces = list(secrets._pieces(text))
        assert len(pieces) > 1
        out = redact_secrets_in_text(text)
        assert AWS_VALUE not in out and "Ab3dEf6hI" not in out, (gap, offset)


@pytest.mark.parametrize("gap", [1 << 20, (1 << 20) + 7])
def test_a_gap_of_a_piece_or_more_costs_one_refused_run(gap: int) -> None:
    text = "w " * 5000 + NAME + "\n" * gap + AWS_VALUE + " tail\n"
    out = redact_secrets_in_text(text)
    assert AWS_VALUE not in out and out.endswith(f"{MARKER} tail\n") and out.startswith("w w")
    assert len(out) < 11_000


# -- linear time ---------------------------------------------------------------------


class _Slow(Exception):
    pass


def _cpu(fn: object, text: str, limit: float = 30.0) -> float:
    def alarm(*_: object) -> None:
        raise _Slow(f"over {limit} s")

    old = signal.signal(signal.SIGALRM, alarm)
    signal.setitimer(signal.ITIMER_REAL, limit)
    start = time.process_time()
    try:
        fn(text)  # type: ignore[operator]
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    return time.process_time() - start


_AWS_FAMILIES = {
    "newlines": lambda n: NAME + "\n" * n,
    "newline-dash": lambda n: NAME + "\n- " * (n // 3),
    "space-newline": lambda n: NAME + " \n" * (n // 2),
    "spaces": lambda n: NAME + " " * n,
    "quotes": lambda n: NAME + '"' * n,
    "hyphens": lambda n: NAME + "-" * n,
    "hyphens and a word": lambda n: NAME + "-" * n + "x",
    "mixed": lambda n: NAME + "=, -:" * (n // 5),
    "escapes": lambda n: NAME + "\\n" * (n // 2),
    "unicode escapes": lambda n: NAME + "\\u003e" * (n // 6),
    "markup": lambda n: NAME + "|>*`" * (n // 4),
    "tags": lambda n: "<SecretAccessKey></SecretAccessKey>" * (n // 35),
    "escapes and words": lambda n: (NAME + "\\n" * 100 + "w" * 39 + " ") * (n // 261),
    "names and hyphens": lambda n: (NAME + "-" * 200) * (n // 221),
    "many names": lambda n: (NAME + " ") * (n // 22),
}


@pytest.mark.parametrize("family", sorted(_AWS_FAMILIES))
def test_the_aws_pattern_is_linear_in_the_gap(family: str) -> None:
    """Quadratic before: a name and 160 000 newlines took 68 s; 8x the text is 64x the time."""
    pattern = re.compile(secrets._AWS_SECRET)
    times = {
        n: min(_cpu(lambda t: list(pattern.finditer(t)), _AWS_FAMILIES[family](n)) for _ in range(2))
        for n in (20_000, 160_000)
    }
    assert times[160_000] < 6, times
    assert times[160_000] <= 24 * max(times[20_000], 0.02), times  # 8x is linear, 64x is not


@pytest.mark.parametrize("family", sorted(_AWS_FAMILIES))
def test_a_whole_call_is_linear_in_the_gap(family: str) -> None:
    times = {
        n: min(_cpu(redact_secrets_in_text, _AWS_FAMILIES[family](n)) for _ in range(2))
        for n in (20_000, 160_000)
    }
    assert times[160_000] < 10, times
    assert times[160_000] <= 24 * max(times[20_000], 0.05), times


_TRIGGER_FAMILIES = {
    "sequences": lambda n: NAME + "\x1b[0m" * (n // 4) + "x",
    "written sequences": lambda n: NAME + "\\u001b[0m" * (n // 8) + "x",
    "split name": lambda n: "AWS_SECRET" + "\x1b[0m" * (n // 4) + "_ACCESS_KEY x",
    "name parts": lambda n: "aws_" + "\x1b[0m" * (n // 4) + "secret_" + "\x1b[0m" * (n // 4) + "zzz",
    "continuations": lambda n: NAME + "\\\n" * (n // 2) + "x",
    "backslashes": lambda n: NAME + "\\" * n + "x",
    "escapes": lambda n: NAME + "\\n" * (n // 2) + "x",
    "unicode escapes": lambda n: NAME + "\\u003e" * (n // 6) + "x",
    "markup": lambda n: NAME + "|>*`" * (n // 4) + "x",
    "names": lambda n: NAME * (n // len(NAME)),
    "names and gaps": lambda n: (NAME + " " * 4100 + "w ") * (n // 4130),
    "names and sequences": lambda n: ("\x1b[0m" + NAME) * (n // 26),
    "refused word": lambda n: NAME + " " * 5000 + "w" * n,
}


@pytest.mark.parametrize("family", sorted(_TRIGGER_FAMILIES))
def test_the_refusal_trigger_is_linear(family: str) -> None:
    """A name followed by sequences once took time quadratic in the bound; so would two runs in a row."""
    search = secrets._aws_long_gap().finditer
    times = {
        n: min(_cpu(lambda t: list(search(t)), _TRIGGER_FAMILIES[family](n)) for _ in range(2))
        for n in (20_000, 160_000)
    }
    assert times[160_000] < 5, times
    assert times[160_000] <= 24 * max(times[20_000], 0.03), times


@pytest.mark.parametrize("family", sorted(_TRIGGER_FAMILIES))
def test_a_whole_call_is_linear_on_the_trigger_families(family: str) -> None:
    times = {
        n: min(_cpu(redact_secrets_in_text, _TRIGGER_FAMILIES[family](n)) for _ in range(2))
        for n in (20_000, 160_000)
    }
    assert times[160_000] < 12, times
    assert times[160_000] <= 24 * max(times[20_000], 0.05), times


_PATTERN_FAMILIES = {
    "spaces": lambda n: " " * n,
    "newlines": lambda n: "\n" * n,
    "alnum run": lambda n: "a" * n,
    "hex run": lambda n: "0" * n + "g",
    "sk-ant- repeated": lambda n: "sk-ant-" * (n // 7),
    "ghp_ repeated": lambda n: "ghp_" * (n // 4),
    "url starts": lambda n: "://a:" * (n // 5),
    "url run": lambda n: "://u:" + "p" * n,
    "escape run": lambda n: "://u:" + "\\u0041" * (n // 6),
    "backslashes": lambda n: "\\" * n,
}


@pytest.mark.parametrize("rule_id", [str(r["id"]) for r in _RULES])
def test_every_rule_pattern_is_linear_on_adversarial_text(rule_id: str) -> None:
    rule = next(r for r in _RULES if str(r["id"]) == rule_id)
    for name, make in _PATTERN_FAMILIES.items():
        small = _cpu(lambda t: list(rule["pattern"].finditer(t)), make(20_000))
        large = _cpu(lambda t: list(rule["pattern"].finditer(t)), make(160_000))
        assert large < 5, (rule_id, name, large)
        assert large <= 24 * max(small, 0.03), (rule_id, name, small, large)


_PEAK = textwrap.dedent(
    """
    import resource, sys
    kind, mb = sys.argv[1], float(sys.argv[2])
    secret = "ghp_" + "Qw3rTy5uIo7pAs9dFg1hJk3lZx5cVb7nMq9w"
    unit = {"nows": "a\\x1b[m", "control": "\\x1b[m", "lone": "\\x01", "dense": "a\\x1b[m "}[kind]
    text = unit * (int(mb * 1048576) // len(unit)) + " " + secret + "\\n"
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    from novafabric.capture.secrets import redact_secrets_in_text, scan_text_rule_ids
    out = redact_secrets_in_text(text)
    ids = scan_text_rule_ids(text)
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print((after - before) // 1024, len(out), secret[4:] in out, "[REDACTED:scan-limit]" in out, ids)
    """
)


@pytest.mark.parametrize("kind", ["nows", "control", "lone"])
def test_a_64_mb_text_of_nothing_but_sequences_costs_little_and_leaves_no_secret(
    kind: str,
) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("NOVA")}
    done = subprocess.run(
        [sys.executable, "-c", _PEAK, kind, "64"],
        capture_output=True, text=True, timeout=600, check=True, env=env,
    )
    peak_mb, length, left, marker, ids = done.stdout.split(None, 4)
    assert int(peak_mb) <= 16  # over the 64 MB text itself: it is refused, not copied
    assert left == "False" and marker == "True"
    assert "scan-limit" in ids and "github-token" in ids
    assert int(length) < 1024


def test_a_dense_text_cut_into_pieces_keeps_what_it_holds_to_a_piece() -> None:
    """2.5 MB with a sequence every 5 bytes: cut at its whitespace, not refused.

    Whole, it holds 500 000 sequences (+33 MB measured); a piece holds at most 128 000.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("NOVA")}
    done = subprocess.run(
        [sys.executable, "-c", _PEAK, "dense", "2.5"],
        capture_output=True, text=True, timeout=600, check=True, env=env,
    )
    peak_mb, length, left, marker, ids = done.stdout.split(None, 4)
    assert int(peak_mb) <= 18, done.stdout
    assert left == "False" and marker == "False"  # nothing refused, the secret masked
    assert ids.strip() == "['github-token']"


@pytest.mark.parametrize("name", [NAME, "AWS-Secret-Key", "se\x1b[0mcret_access_key", "secret\\u001b[1m_access_key"])
@pytest.mark.parametrize("gap", [" ", "\\", "\x1b[0m", "\\\n"])
@pytest.mark.parametrize("count", [0, BOUND, BOUND + 1])
def test_a_skipped_search_for_long_gaps_would_have_found_none(name: str, gap: str, count: int) -> None:
    for text in (f"{name}{gap * count}{AWS_VALUE}", f"{'x ' * 3000}{name}{gap * count}{AWS_VALUE}"):
        found = [m.span() for m in secrets._long_gaps(text)]
        assert found == [m.span() for m in secrets._aws_long_gap().finditer(text)]
        assert bool(found) == (count > BOUND)


def test_the_long_gap_pattern_is_not_compiled_for_a_text_that_cannot_match() -> None:
    """Compiling it took 0.1 s and more in every process that imports the scanner."""
    code = (
        "from novafabric.capture import secrets\n"
        "secrets.redact_secrets_in_text('plain text ' * 5000)\n"
        "assert secrets._aws_long_gap.cache_info().currsize == 0\n"
        "secrets.redact_secrets_in_text('aws_secret_access_key' + ' ' * 5000 + 'x')\n"
        "assert secrets._aws_long_gap.cache_info().currsize == 1\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_a_text_met_too_deep_in_the_stack_is_refused_whole() -> None:
    """With no room left to compile the long-gap pattern nothing passes unsearched."""
    text = "AWS_SECRET_ACCESS_KEY" + "=" * 5000 + "A" * 40
    pieces: list[tuple[int, int, bool]] = []

    def descend() -> None:
        secrets._aws_long_gap.cache_clear()
        try:
            descend()
        finally:
            if not pieces:
                with contextlib.suppress(RecursionError):
                    pieces.extend(secrets._pieces(text))

    with pytest.raises(RecursionError):
        descend()
    assert pieces == [(0, len(text), True)]
    assert [m.span() for m in secrets._long_gaps(text)] == [(0, len(text))]


@pytest.mark.parametrize("unit", ["https://user:pw@h/ ", "x://u:abc%40 "], ids=["plain", "encoded"])
def test_many_matches_in_one_structure_value_take_linear_time(unit: str) -> None:
    """A string of a structure was copied whole for each of its matches."""

    def mask(count: int) -> tuple[float, str]:
        start = time.process_time()
        masked = secrets._redact_named("arg", unit * count, lambda _id: "mask")
        return time.process_time() - start, masked

    one = mask(1)[1]
    assert "[REDACTED:" in one
    small = min(mask(5_000)[0] for _ in range(3))
    # The best of three for both sizes: one slow run on a shared runner is not a slowdown.
    runs = [mask(20_000) for _ in range(3)]
    large = min(seconds for seconds, _ in runs)
    assert all(masked == one * 20_000 for _, masked in runs)
    assert large < 10 * small  # 4 times the text; it was about 30 times the work
