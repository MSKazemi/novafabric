"""The secret scanner's memory and work do not grow with the size of the text.

A text over ``_SCAN_SMALL_CHARS`` is scanned in pieces cut after whitespace, each with a
bounded number of control sequences. A piece that cannot be cut inside the limits is not
passed on unscanned: it is replaced whole by a ``scan-limit`` marker.

The cut logic is tested with the limits made small, against the whole-text scan; the
real limits are tested by size, on texts that are cheap to refuse.
"""

from __future__ import annotations

import json
import os
import random
import string
import subprocess
import sys
import textwrap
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
    whole = [
        str(rule["id"])
        for rule in _RULES
        if rule["pattern"].search(text)
        or next(secrets._view_spans(rule, secrets.View(text)), None) is not None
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
    assert secrets._SCAN_OVERLAP_CHARS == 16 * 1024 and "16 KiB" in doc
    assert "[REDACTED:scan-limit]" in section and secrets._SCAN_LIMIT_ID == "scan-limit"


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
