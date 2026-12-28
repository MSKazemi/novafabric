"""Where a large text is cut for scanning, no match is split.

A text is read in windows (:func:`~novafabric.capture.secrets._text_segments`) and a
large one is matched in pieces (:func:`~novafabric.capture.secrets._pieces`). Both cut
after whitespace, and several rules match across whitespace. The sizes are shrunk here
and each secret is moved over the offsets at which it straddles a cut; the result has to
be what redacting the unsplit text gives.
"""

from __future__ import annotations

import io
from collections.abc import Sequence

import pytest

from novafabric.capture import secrets as secrets_mod

WINDOW = 512
OVERLAP = 320
#: A window is cut at least OVERLAP before the end of what has been read.
FIRST_CUT = WINDOW - OVERLAP
SECOND_CUT = 2 * WINDOW - OVERLAP
#: Offsets swept beyond those at which a secret straddles a boundary.
SLACK = 16

LINE = "MIIEow" + "Qm9ndXNLZXlCb2R5" * 3 + "abcdefghij"
BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
END = "-----END " + "RSA PRIVATE KEY-----"
PASSWORD = "Zq7" + "hunter2xyz99"
TOKEN = "tk9" + "Abcdefgh12345678ijkl"
AWS = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYzzFAKEKEY0"

#: ``(text holding a secret, what must not be left of it)``: each has whitespace in the
#: match, or in what the rule reads behind it.
SECRETS = {
    "private-key": (f"{BEGIN}\n{LINE}\n{LINE}\n{LINE}\n{END}", LINE),
    "private-key-one-line": (f"{BEGIN} {LINE} {LINE} shortTailQ9 {END}", "shortTailQ9"),
    "name-equals": (f"password = {PASSWORD}", PASSWORD),
    "name-colon": (f"password: {PASSWORD}", PASSWORD),
    "arrow": (f"password => '{PASSWORD}'", PASSWORD),
    "bearer": (f"Authorization: Bearer {TOKEN}", TOKEN),
    "aws": (f"aws_secret_access_key = {AWS}", AWS),
    "aws-long-gap": (f"AWS_SECRET_ACCESS_KEY{' ' * 90}\n{AWS}", AWS),
    "password-field": (f'{{"password": "{PASSWORD}" \n  }}', PASSWORD),
    "credential-field": (f'{{"access_token": "{PASSWORD}"\n\n}}', PASSWORD),
    "api-key-field": (f'{{"api_key": "{PASSWORD}" \n }}', PASSWORD),
}
NAMED = ("name-equals", "name-colon", "arrow", "password-field", "credential-field",
         "api-key-field")


def _mask(_rule_id: str) -> str:
    return "mask"


def _around(boundary: int, body: str) -> range:
    """The offsets at which *body* straddles *boundary*, and :data:`SLACK` on each side."""
    return range(max(0, boundary - len(body) - SLACK), boundary + SLACK + 1)


def _window_offsets(body: str) -> list[int]:
    """Across both cuts, and where the first read ends. Only a long *body* reaches the
    second cut before the offset ``WINDOW + 40``, where the sweep stops."""
    read_end = range(WINDOW - SLACK, WINDOW + SLACK + 1)
    second = (o for o in _around(SECOND_CUT, body) if o < WINDOW + 40)
    return sorted({*_around(FIRST_CUT, body), *read_end, *second})


def _assert_reaches(
    texts: list[tuple[int, str]], boundary: int, body: str, value: str
) -> None:
    """The sweep tests something: at some offset *boundary* falls inside *value*, and at
    some a cut after the last whitespace before it would part *value* from what is
    before it in *body*."""
    inside = parted = False
    for offset, text in texts:
        start = offset + 1
        at = start + body.index(value)
        naive = max(text.rfind(space, 0, boundary) for space in " \n") + 1
        inside = inside or at < boundary < at + len(value)
        parted = parted or start < naive <= at
    assert inside, "no offset puts the boundary inside the value"
    assert parted, "no offset lets a cut at whitespace part the value"


def _texts(body: str, offsets: Sequence[int]) -> list[tuple[int, str]]:
    """*body* after *offset* characters, with and without whitespace before it."""
    tail = "tail line\n" * 40
    words = "log line ok\n" * (max(offsets) // 12 + 1)
    return [
        (offset, f"{head} {body}\n{tail}")
        for offset in offsets
        for head in (words[:offset], "q" * offset)
    ]


@pytest.fixture
def small_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secrets_mod, "_STREAM_WINDOW_BYTES", WINDOW)
    monkeypatch.setattr(secrets_mod, "_STREAM_OVERLAP_BYTES", OVERLAP)


@pytest.mark.parametrize("name", SECRETS)
def test_a_window_cut_splits_no_secret(small_windows: None, name: str) -> None:
    body, value = SECRETS[name]
    texts = _texts(body, _window_offsets(body))
    _assert_reaches(texts, FIRST_CUT, body, value)
    for offset, text in texts:
        segments = list(secrets_mod._text_segments(io.BytesIO(text.encode()), None))
        assert "".join(segments) == text, offset
        masked = "".join(secrets_mod._redact(s, secrets_mod._RULES, _mask) for s in segments)
        assert value not in masked, offset
        assert masked == secrets_mod._redact(text, secrets_mod._RULES, _mask), offset


def _mask_named(segment: str) -> str:
    """The named rules between the stray bytes, as ``_mask_named_in_text`` applies them."""
    parts: list[str] = []
    done = 0
    for start, end in secrets_mod._between_stray_bytes(segment):
        parts.append(segment[done:start])
        parts.append(secrets_mod._redact(segment[start:end], secrets_mod._NAME_RULES, _mask))
        done = end
    parts.append(segment[done:])
    return "".join(parts)


@pytest.mark.parametrize("name", NAMED)
def test_a_window_cut_splits_no_named_value_in_text_with_bad_bytes(
    small_windows: None, name: str
) -> None:
    body, value = SECRETS[name]
    body = f"{body} \udce9"
    texts = _texts(body, _window_offsets(body))
    _assert_reaches(texts, FIRST_CUT, body, value)
    for offset, text in texts:
        data = text.encode("utf-8", errors="surrogateescape")
        segments = list(
            secrets_mod._text_segments(io.BytesIO(data), None, "surrogateescape")
        )
        assert "".join(segments) == text, offset
        masked = "".join(_mask_named(s) for s in segments)
        assert value not in masked, offset
        assert masked == _mask_named(text), offset


@pytest.mark.parametrize("name", SECRETS)
def test_a_piece_cut_splits_no_secret(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    body, value = SECRETS[name]
    texts = _texts(body, _around(WINDOW, body))  # a piece is WINDOW characters here
    _assert_reaches(texts, WINDOW, body, value)
    whole = [secrets_mod._redact(text, secrets_mod._RULES, _mask) for _offset, text in texts]
    monkeypatch.setattr(secrets_mod, "_SCAN_PIECE_CHARS", 512)
    monkeypatch.setattr(secrets_mod, "_SCAN_SMALL_CHARS", 40)
    monkeypatch.setattr(secrets_mod, "_SCAN_OVERLAP_CHARS", OVERLAP)
    for (offset, text), expected in zip(texts, whole, strict=True):
        masked = secrets_mod._redact(text, secrets_mod._RULES, _mask)
        assert value not in masked, offset
        assert masked == expected, offset


def test_a_cut_does_not_hide_the_word_that_marks_a_page_token(small_windows: None) -> None:
    body, value = "next token = abc12345defg", "abc12345defg"
    texts = _texts(body, _window_offsets(body))
    _assert_reaches(texts, FIRST_CUT, body, value)
    for offset, text in texts:
        segments = list(secrets_mod._text_segments(io.BytesIO(text.encode()), None))
        masked = "".join(secrets_mod._redact(s, secrets_mod._RULES, _mask) for s in segments)
        # A long run of one letter is itself masked, split or not.
        assert masked == secrets_mod._redact(text, secrets_mod._RULES, _mask), offset
        assert value in masked, offset


@pytest.mark.parametrize(
    "unit",
    ["abc.", f'{{"password": "{PASSWORD}",', "token = abc12345", f"password = {PASSWORD} "],
    ids=["no-whitespace", "every-space-in-a-match", "names-run-together", "back-to-back"],
)
def test_what_is_carried_between_reads_stays_bounded(small_windows: None, unit: str) -> None:
    text = unit * (20 * WINDOW // len(unit))
    segments = list(secrets_mod._text_segments(io.BytesIO(text.encode()), None))
    assert "".join(segments) == text
    bound = (secrets_mod._STREAM_MAX_CARRY_WINDOWS + 1) * WINDOW
    assert max(len(segment) for segment in segments) <= bound
