"""A character that nobody sees does not keep text from the reader cleaner's rules.

Below ``admin``, the console reads show text that a user wrote only after its e-mail
addresses, credentials and server paths are taken out. A zero-width space or a bidi
control inside one of them changes nothing for who reads it, so it changes nothing for
the rules either.
"""

from __future__ import annotations

import sys
import time
import unicodedata

import pytest

pytest.importorskip("fastapi")

from novafabric.serve.reader_text import (  # noqa: E402
    MAX_CHECKED_CHARS,
    clean_record,
    clean_text,
)

ADDRESS = "jane.roe@example.org"
#: Built from two pieces: a literal that looks like a key is refused on push.
KEY = "sk-ant-" + "a1B2c3D4" * 4
INVISIBLE = {
    "zero-width space": "\u200b",
    "zero-width non-joiner": "\u200c",
    "zero-width joiner": "\u200d",
    "word joiner": "\u2060",
    "byte-order mark": "\ufeff",
    "soft hyphen": "\u00ad",
    "left-to-right mark": "\u200e",
    "right-to-left override": "\u202e",
    "left-to-right isolate": "\u2066",
    "grapheme joiner": "\u034f",
    "variation selector": "\ufe0f",
    "tag character": "\U000e0061",
    "null": "\x00",
}


def _seen(text: str) -> str:
    """*text* without the characters of :data:`INVISIBLE`."""
    return text.translate({ord(ch): None for ch in INVISIBLE.values()})


def _split(secret: str, invisible: str) -> list[str]:
    """*secret* with *invisible* at each place inside it in turn, and at all of them."""
    once = [secret[:at] + invisible + secret[at:] for at in range(1, len(secret))]
    return [*once, invisible.join(secret)]


@pytest.mark.parametrize("invisible", INVISIBLE.values(), ids=list(INVISIBLE))
def test_a_split_address_is_masked_whole(invisible: str) -> None:
    for written in _split(ADDRESS, invisible):
        assert _seen(clean_text(f"ask {written} today")) == "ask [MASKED:email] today", repr(
            written
        )


@pytest.mark.parametrize("invisible", INVISIBLE.values(), ids=list(INVISIBLE))
@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("password=hunter2x9", "hunter2x9"),
        ("Authorization: Bearer abcdEFGH12345678", "abcdEFGH12345678"),
        (f"the provider refused {KEY} today", KEY),
        ("postgresql://erin:s3cretpw9@db/nova", "s3cretpw9"),
    ],
    ids=["named", "header", "bare-key", "url"],
)
def test_a_split_credential_is_masked(invisible: str, text: str, secret: str) -> None:
    for written in _split(text, invisible):
        found = _seen(clean_text(written))
        assert secret[-6:] not in found and "[REDACTED]" in found, repr(written)


@pytest.mark.parametrize("invisible", INVISIBLE.values(), ids=list(INVISIBLE))
@pytest.mark.parametrize(
    "location",
    [
        "/srv/erin/secret-plan.txt",
        r"C:\Users\erin\secret-plan.txt",
        r"\\fileserver\erin\secret-plan.txt",
        "-I/srv/erin/secret-plan.txt",
    ],
)
def test_a_split_server_path_is_shortened(invisible: str, location: str) -> None:
    for written in _split(location, invisible):
        found = _seen(clean_text(f"see {written}"))
        assert "erin" not in found and "secret-plan.txt" in found, repr(written)


def test_every_format_character_of_unicode_is_seen_through() -> None:
    formats = [
        chr(point)
        for point in range(sys.maxunicode + 1)
        if unicodedata.category(chr(point)) == "Cf"
    ]

    missed = [
        f"U+{ord(ch):04X}"
        for ch in formats
        if "roe" in clean_text(f"ask jane.r{ch}oe@exam{ch}ple.org today")
    ]

    assert not missed


@pytest.mark.parametrize(
    "text",
    [
        "می\u200cخواهم این را ببینم",  # Persian, with a zero-width non-joiner
        "क्\u200dष and क्\u200cष",  # Devanagari, with both joiners
        "a family: \U0001f468\u200d\U0001f469\u200d\U0001f467 \u2764\ufe0f",
        "Donau\u00addampf\u00adschiff",
        "\u200fשלום (NovaFabric)\u200f",
        "\ufeffฉันกิน\u200bข้าว",
    ],
    ids=["persian", "devanagari", "emoji", "soft-hyphen", "hebrew", "thai"],
)
def test_text_with_nothing_to_mask_is_left_as_written(text: str) -> None:
    assert clean_text(text) == text


def test_the_words_beside_a_mask_keep_their_joiners() -> None:
    persian = "می\u200cخواهم"
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"

    found = clean_text(f"{persian} jane\u200b.roe@example.org\n{family} password=hunter2x9")

    assert found == f"{persian} [MASKED:email]\n{family} password=[REDACTED]"


def test_an_invisible_character_that_sets_a_path_apart_still_does() -> None:
    # Without it the path would read as part of the word before it.
    found = clean_text(f"{ADDRESS} see\u200b/srv/erin/secret-plan.txt {ADDRESS}")

    assert "/srv" not in found and "erin" not in found and "secret-plan.txt" in found


def test_a_split_key_of_a_user_map_still_hides_its_value() -> None:
    found = clean_record({"meta\u200bdata": {"pass\u200bword": "hunter2x9"}})

    assert "hunter2x9" not in repr(found)


@pytest.mark.parametrize(
    "piece",
    ["a\u200b", "a.\u200b", "@a.\u200b", "/a\u200b", "a \u200b", "token='\u200b", "\u200b "],
)
def test_the_longest_text_that_is_checked_is_cleaned_in_time(piece: str) -> None:
    text = (piece * MAX_CHECKED_CHARS)[: MAX_CHECKED_CHARS - len(ADDRESS) - 1] + " " + ADDRESS
    started = time.monotonic()

    found = clean_text(text)

    assert time.monotonic() - started < 20  # far above what linear work takes
    assert "jane" not in found
