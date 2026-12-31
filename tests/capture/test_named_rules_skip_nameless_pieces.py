"""A stretch between bad bytes that no name rule can match is not searched."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture import secrets as secrets_mod

VALUE = "hunter2" + "hunter2"

#: Stretches a name rule reads something in, in the spellings that could be missed.
NAMING = (
    f"retry with password={VALUE} after failure",
    f"retry with PassPhrase: {VALUE} after failure",
    f"export CLIENT_SECRET={VALUE} then run",
    f'{{"refreshToken": "{VALUE}"}} was sent',
    f'{{"Api-Key": "{VALUE}"}} was sent',
    f"the access_key={VALUE} was sent",
    f"retry with pa\u017f\u017fword={VALUE} after failure",  # long s folds to s
    f"retry with pass\x1b[0mword={VALUE} after failure",
    "the value [REDACTED:named-secret-value] and more text",
)


def _every_match_names(pattern: str) -> bool:
    """True when every match of *pattern* reads one of the words ``_names_nothing`` looks for.

    Walks the parsed pattern one path at a time, keeping for each the last literals read and
    whether a word was among them. The parser factors a common prefix out of alternatives,
    so a word can run across a branch. A lookaround takes no text and is passed over.
    """
    words = secrets_mod._NAME_ANCHOR_RE

    def walk(items: Any, states: set[tuple[str, bool]]) -> set[tuple[str, bool]]:
        for op, arg in items:
            if all(named for _, named in states):
                break
            name = str(op)
            if name == "LITERAL":
                grown = {((tail + chr(arg))[-3:], named) for tail, named in states}
                states = {
                    ("", True) if named or words.search(tail) else (tail, False)
                    for tail, named in grown
                }
            elif name == "SUBPATTERN":
                states = walk(arg[3], states)
            elif name == "ATOMIC_GROUP":
                states = walk(arg, states)
            elif name == "BRANCH":
                states = set().union(*(walk(branch, states) for branch in arg[1]))
            elif name.endswith(("_REPEAT", "_QUANTIFIER")):
                low, _, sub = arg
                after = walk(sub, states)
                states = after if low else states | after
            elif name not in ("ASSERT", "ASSERT_NOT", "AT"):
                states = {("", named) for _, named in states}
        return states

    return all(named for _, named in walk(re._parser.parse(pattern), {("", False)}))


@pytest.mark.parametrize("rule", secrets_mod._NAME_RULES, ids=lambda rule: str(rule["id"]))
def test_every_match_of_a_name_rule_reads_a_word_the_skip_looks_for(
    rule: dict[str, Any],
) -> None:
    # A rule or an alternative that names a value by another word would be skipped.
    assert _every_match_names(rule["pattern"].pattern)


@pytest.mark.parametrize(
    ("pattern", "names"),
    [
        (r"(?i:password|secret)=\S+", True),
        (r"(?i:api|access)[_-]?key=\S+", True),
        (r"(?i:password|credential)=\S+", False),
        (r"(?:client[_-]?(?i:secret)|(?i:passcode|pin))=\S+", False),
        (r"(?=(?i:pas))\w+=\S+", False),
        (r"(?:token)?=\S+", False),
    ],
)
def test_the_check_sees_an_alternative_without_such_a_word(pattern: str, names: bool) -> None:
    assert _every_match_names(pattern) is names


@pytest.mark.parametrize("piece", NAMING)
def test_a_piece_that_could_name_a_value_is_searched(piece: str) -> None:
    assert not secrets_mod._names_nothing(piece)


def test_a_long_piece_is_searched() -> None:
    assert not secrets_mod._names_nothing("x " * secrets_mod._GAP_MAX)


def test_a_nameless_piece_is_not_searched_and_the_masking_is_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ordinary = b"2026-01-01 INFO worker step ok latency=12ms \x80 id=42 shard done\n"
    named = f"retry with password={VALUE} after \x00failure\n".encode() + b"\x80\n"
    data = ordinary * 50 + named
    searched: list[str] = []
    matches = secrets_mod._matches

    def spy(text: str, rules: list[dict[str, object]]) -> list[object]:
        searched.append(text)
        return matches(text, rules)

    def masked(name: str) -> bytes:
        capsule = tmp_path / name
        capsule.mkdir()
        (capsule / "run.log").write_bytes(data)
        scanner = secrets_mod.SecretScannerV0(capsule, "run1")
        with (capsule / "run.log").open("rb") as fh:
            scanner._mask_named_in_text(fh, "run.log", "log", len(data), 0o600, "sha256:0")
        return (capsule / "run.log").read_bytes()

    monkeypatch.setattr(secrets_mod, "_matches", spy)
    skipping = masked("skipping")
    assert searched and all("password" in piece for piece in searched)
    monkeypatch.setattr(secrets_mod, "_names_nothing", lambda piece: False)
    assert masked("searching") == skipping
    assert VALUE.encode() not in skipping
