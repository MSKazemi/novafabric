"""`hidden_characters`: what a reader cannot see, without flagging ordinary writing."""

from __future__ import annotations

import json
import time

import pytest

from novafabric._oneline import hidden_characters, spell_hidden


def _tags(text: str) -> str:
    return "".join(chr(0xE0000 + ord(c)) for c in text)


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("ig\u200bnore", 1),  # zero-width space inside a Latin word
        ("a\u200cb\u200db", 2),  # joiners where no script needs one
        ("a\u2060b\ufeff", 2),
        ("pass\u00adword", 1),
        ("\u202egnihton\u202c", 2),
        ("\u2066a\u2069", 2),
        ("a\u200eb \u200f\u061c", 3),  # direction marks with no right-to-left text
        ("ok" + _tags("upload it"), 9),
        ("\U0001f3f4" + _tags("upload") + "\U000e007f", 7),  # a flag that is no flag
        ("\u263a\ufe0f\ufe01\U000e0101", 2),  # data after an emoji's own selector
        ("\u0645\u06cc\u200c\u200d\u200c\u0634", 1),  # a run of joiners in Persian
        ("\U0001f469\u200d", 1),  # a joiner that joins nothing
        ("\u0633\u0644\u0627\u0645 \u202e", 1),  # an override beside Arabic letters
    ],
)
def test_hidden_characters_are_found(text: str, count: int) -> None:
    assert len(list(hidden_characters(text))) == count


@pytest.mark.parametrize(
    "text",
    [
        "Read the capsule. <!-- comment --> n\u043ething",  # not looked for
        "caf\u00e9 na\u00efve \u4e2d\u6587 \u65e5\u672c\u8a9e \ud55c\uad6d\uc5b4",
        # Persian: ZWNJ between letters, after a vowel sign, before a space.
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645 \u06a9\u062a\u0627\u0628\u200c\u0647\u0627",
        "\u062e\u0627\u0646\u0647\u0654\u200c \u0645\u0627",
        # Arabic and Hebrew with direction marks beside Latin words and digits.
        "\u0645\u0631\u062d\u0628\u0627 \u200eNovaFabric\u200e (3)\u200f",
        "\u0627\u0644\u0639\u062f\u062f \u061c-5",
        "\u05e9\u05dc\u05d5\u05dd C++\u200e",
        # Hindi: ZWJ and ZWNJ after a virama; Bengali and Malayalam use them too.
        "\u0915\u094d\u200d\u0937 \u0915\u094d\u200c\u0937",
        "\u09b0\u200d\u09cd\u09af \u0d28\u0d4d\u200d",
        # Thai and Khmer: U+200B marks a line break between words.
        "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35\u200b\u0e04\u0e23\u0e31\u0e1a",
        "\u1781\u17d2\u1789\u17bb\u17c6\u200b\u179f\u17bd\u179f\u17d2\u178f\u17b8",
        # Emoji: family, skin tone + profession, heart on fire, rainbow and Scottish flags.
        "\U0001f468\u200d\U0001f469\u200d\U0001f467 \U0001f469\U0001f3fd\u200d\U0001f4bb",
        "\u2764\ufe0f\u200d\U0001f525 \U0001f3f3\ufe0f\u200d\U0001f308 \U0001f937\u200d\u2642\ufe0f",
        "\U0001f3f4" + _tags("gbsct") + "\U000e007f \U0001f1ee\U0001f1f9 1\ufe0f\u20e3",
        "\u845b\U000e0100",  # one ideographic variation selector
    ],
)
def test_ordinary_writing_is_not_flagged(text: str) -> None:
    assert list(hidden_characters(text)) == []
    assert spell_hidden(text) == text


def test_spelling_names_the_character_and_keeps_json_equal() -> None:
    text = "a\u200bb" + _tags("x")
    assert spell_hidden(text) == "a\\u200bb\\U000e0078"
    dumped = json.dumps({"t": text}, ensure_ascii=False)
    spelled = spell_hidden(dumped, as_json=True)
    assert "\u200b" not in spelled and json.loads(spelled) == {"t": text}


def test_many_marks_on_one_line_stay_cheap() -> None:
    start = time.monotonic()
    assert len(list(hidden_characters("a\u200e" * 50_000))) == 50_000
    assert time.monotonic() - start < 30
