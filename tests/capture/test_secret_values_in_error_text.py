"""What a submit client prints is recorded without the command's secret values.

A client may repeat a value alone, or the JSON it was in with other spacing. Every
value here is synthetic.
"""
from __future__ import annotations

import json
import time

import pytest

from novafabric.capture.secrets import mask_flag_values_in_text, mask_secret_flag_values

MARK = "[REDACTED:secret-flag-value]"
LONG = "hunter2" + "longer"


def _text(text: str, *argv: str) -> str:
    return mask_flag_values_in_text(text, ["tool", *argv])


@pytest.mark.parametrize("argument", [
    f'{{"secret": {{"user": "bob", "password": "{LONG}"}}}}',
    f'{{"token": ["{LONG}"]}}',
    f'--config={{"secret": {{"a": [1, {{"b": "{LONG}"}}]}}}}',
    f'--token={{"user": "bob", "x": "{LONG}"}}',  # masked whole, by the flag's name
    f"{{'password': '{LONG}'}}",  # masked whole, because strict JSON refuses it
    f'{{"password": "{LONG}",}}',
    f"{{password: {LONG}}}",
])
def test_a_value_inside_a_masked_object_is_masked_alone_too(argument: str) -> None:
    assert _text(f"auth failed for {LONG}, bob", argument) == f"auth failed for {MARK}, bob"


def test_a_long_number_inside_a_secret_object_is_masked() -> None:
    argument = '{"secret": {"pin": 90817263, "rate": 1.50}}'
    assert _text("pin 90817263 rate 1.50", argument) == f"pin {MARK} rate {MARK}"


@pytest.mark.parametrize("shown", [
    lambda doc: json.dumps(doc, separators=(",", ":")),
    lambda doc: json.dumps(doc, indent=2),
    lambda doc: json.dumps(json.dumps(doc, separators=(",", ":"))),
    repr,
])
def test_json_shown_with_other_spacing_holds_no_value(shown: object) -> None:
    doc = {"secret": {"user": "bob", "pin": 123, "password": LONG, "l": ["ab1"]},
           "password": "x9", "name": "n"}
    out = _text("bad: " + shown(doc), json.dumps(doc))  # type: ignore[operator]
    for value in ("bob", "123", LONG, "ab1", "x9"):
        assert value not in out
    assert "name" in out and "user" in out and out.startswith("bad: ")


def test_a_short_value_is_masked_after_its_name_and_in_quotes_only() -> None:
    argument = '{"password": "ab1", "secret": {"user": "bob"}}'
    assert _text("bobby: job ab1 of bob", argument) == "bobby: job ab1 of bob"
    assert _text('password=ab1, password: ab1, user "bob"', argument) == (
        f'password={MARK}, password: {MARK}, user "{MARK}"')


@pytest.mark.parametrize(("argv", "text"), [
    (["--password", "true"], "it is true that the queue is full"),
    (["--token", "123456"], "job 1234567 and 0123456 were refused"),
    (["--token", "queue"], "the queues are full"),
])
def test_an_ordinary_word_or_part_of_a_longer_one_stays(argv: list[str], text: str) -> None:
    assert _text(text, *argv) == text


@pytest.mark.parametrize(("value", "text"), [
    ("true", "bad --password true"), ("true", "password=true"),
    ("123456", "job 123456"), ("123456", "x123456y"), ("123456", "%20123456"),
    ("abcdef", "abcdef"), ("abcdef", r"line\nabcdef"), ("abcdef", r"\u003cabcdef>"),
    ("abcdef", "\x1b[0;31mabcdef\x1b[0m"), ("abcdef", "7abcdef_x"),
    ("abcdefgh", "xabcdefghx"), ("hunter2", "xhunter2x"),
])
def test_in_doubt_the_value_is_masked(value: str, text: str) -> None:
    assert _text(text, "--password", value) == text.replace(value, MARK)


def test_a_marker_is_never_masked_again() -> None:
    argv = ("--password", "secret", "--token", "flag-value")
    assert _text("the secret of flag-value", *argv) == f"the {MARK} of {MARK}"
    assert _text(f"a {MARK} b", *argv) == f"a {MARK} b"
    # Only a marker that the scanner writes is passed over.
    assert _text(f"[REDACTED:{LONG}]", "--token", LONG) == f"[REDACTED:{MARK}]"


def test_values_that_overlap_leave_no_rest() -> None:
    assert _text("x abcd1efgh2 y", "--token", "abcd1ef", "--password", "1efgh2") == f"x {MARK} y"
    argument = json.dumps({"password": LONG, "note": "n0te" + "-value"})
    out = _text(f"bad {argument}", "--token", "n0te" + "-value", argument)
    assert out == "bad " + json.dumps({"password": MARK, "note": MARK})


def test_a_quoted_word_of_a_shell_line_is_masked_without_its_quotes() -> None:
    assert _text(f"no user {LONG}", "-c", f"tool --password '{LONG}'") == f"no user {MARK}"


def test_the_work_is_bounded() -> None:
    values = [f"value-{n}-x" for n in range(900)]
    began = time.process_time()
    out = _text("bad " + values[7] + " text" * 20_000, json.dumps({"secret": values}))
    assert out.startswith(f"bad {MARK} text")
    # More values than are looked for: the whole text is withheld.
    many = json.dumps({"secret": [f"value-{n}-x" for n in range(20_000)]})
    assert _text("bad value-19999-x", many) == MARK
    assert time.process_time() - began < 20


@pytest.mark.parametrize("name", [
    "front-end-secret", "min.io-secret", "front-end_secret", "back-end-token", "end-user-token",
    "launch-pad-token", "max-planck-password", "start-secret", "num_api_key",
])
def test_a_plain_word_inside_a_name_does_not_make_it_plain(name: str) -> None:
    assert mask_secret_flag_values(["t", f"--{name}", LONG]) == ["t", f"--{name}", MARK]
    assert mask_secret_flag_values([f'{{"{name}": "{LONG}"}}']) == [f'{{"{name}": "{MARK}"}}']


@pytest.mark.parametrize("name", [
    "pad-token", "pad_token", "eos-token", "max-token", "maxToken", "x-max-tokens", "mask.token",
    "end-token", "stop_token", "no-password",
])
def test_a_plain_name_stays_plain(name: str) -> None:
    assert mask_secret_flag_values(["t", f"--{name}", "v"]) == ["t", f"--{name}", "v"]


def test_a_negated_name_with_a_value_is_masked() -> None:
    assert mask_secret_flag_values([f"--no-reply-password={LONG}", '{"no_password": true}']) == [
        f"--no-reply-password={MARK}", '{"no_password": true}']
