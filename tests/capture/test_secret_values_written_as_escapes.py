"""A secret value with characters written as ``\\uXXXX`` is masked whole (pack 0.15.5).

A JSON writer that keeps to ASCII, such as ``json.dumps``, stores ``é`` as ``\\u00e9``, and
one that is safe inside HTML stores ``&`` as ``\\u0026``. A value goes on over the first.
``\\u0026`` is read as ``&``: the value under a password key goes on over it, and a value after
a name ends there.
"""
from __future__ import annotations

import json
import time

import pytest

from novafabric.capture.secrets import (
    redact_json_strings,
    redact_record_line,
    redact_secrets_in_text,
)

# Made up, and built from pieces so that nothing here looks like a credential.
_VALUES = {
    "inside": "S3cret" + "\u00e9" + "Pass9",
    "first": "\u00e9" + "S3cretPass9",
    "last": "S3cretPass9" + "\u00e9",
    "most": "Abc1" + "\u00e9\u00e8\u00ea\u00f6\u00fc",
    "several": "p\u00e4" + "ssw0rd\u00e9x",
    "another script": "Hunter2x" + "\u4e2d\u6587" + "abcd99",
    "past U+FFFF": "ab\U0001f511" + "cd1234efgh",
}


def _pieces(value: str) -> list[str]:
    """What must not be left of *value*, as ``json.dumps`` writes it."""
    written = json.dumps(value)[1:-1]
    plain = "".join(c if c.isascii() else " " for c in value).split()
    return [written, *(part for part in plain if len(part) > 3),
            *(json.dumps(c)[1:-1] for c in value if not c.isascii())]


def _line(record: object) -> str:
    return json.dumps(record, separators=(",", ":"))


def _assert_gone(out: str, value: str) -> None:
    for piece in _pieces(value):
        assert piece not in out, (piece, out)


@pytest.mark.parametrize("value", _VALUES.values(), ids=_VALUES)
def test_under_a_password_key(value: str) -> None:
    out = redact_record_line(_line({"password": value, "n": 1}))
    _assert_gone(out, value)
    assert json.loads(out) == {"password": "[REDACTED:password-field]", "n": 1}


@pytest.mark.parametrize("value", _VALUES.values(), ids=_VALUES)
def test_under_a_password_key_in_json_in_a_string(value: str) -> None:
    out = redact_record_line(_line({"msg": json.dumps({"password": value})}))
    _assert_gone(out, value)
    assert json.loads(json.loads(out)["msg"]) == {"password": "[REDACTED:password-field]"}


@pytest.mark.parametrize("separator", ["=", ": "])
@pytest.mark.parametrize("value", _VALUES.values(), ids=_VALUES)
def test_after_a_name(value: str, separator: str) -> None:
    out = redact_record_line(_line({"msg": f"password{separator}{value} end"}))
    _assert_gone(out, value)
    assert json.loads(out)["msg"] == f"password{separator}[REDACTED:named-secret-value] end"


@pytest.mark.parametrize("value", _VALUES.values(), ids=_VALUES)
def test_the_stored_line_reads_like_the_structure(value: str) -> None:
    """A digest is taken over the redacted structure, and has to agree with the line."""
    for record in ({"password": value}, {"msg": f"password={value} end"},
                   {"msg": f"token: {value}"}):
        for ascii_only in (True, False):
            line = json.dumps(record, ensure_ascii=ascii_only)
            assert json.loads(redact_record_line(line)) == redact_json_strings(record)


@pytest.mark.parametrize("char", ["&", "<", ">"])
def test_an_ascii_character_written_as_an_escape_under_a_password_key(char: str) -> None:
    escape = f"\\u{ord(char):04x}"
    line = '{"password":"Abc1def2' + escape + 'ghi3jkl4"}'
    out = redact_record_line(line)
    assert json.loads(out) == {"password": "[REDACTED:password-field]"}


@pytest.mark.parametrize("char", ["+", "=", "/"])
def test_a_character_of_a_value_written_as_an_escape_after_a_name(char: str) -> None:
    line = '{"msg":"token=Abc1def2' + f"\\u{ord(char):04x}" + 'ghi3jkl4 end"}'
    assert json.loads(redact_record_line(line))["msg"] == (
        "token=[REDACTED:named-secret-value] end")


def test_the_rest_of_a_value_another_rule_began() -> None:
    value = "0f" * 32 + "-" + "\u00e9" + "tail1234"
    out = redact_record_line(_line({"msg": f"password={value} end"}))
    assert "tail1234" not in out
    assert "u00e9" not in out


@pytest.mark.parametrize("between", ["\u00e9", "\u4e2d"])
@pytest.mark.parametrize("second", ["token=", 'api_key="', "password => ", "client_secret: "])
def test_the_value_of_a_name_that_follows_is_still_masked(between: str, second: str) -> None:
    other = "Zyx98765" + "wvu43210"
    text = f"password=Abc12345{between}{second}{other}"
    for out in (redact_secrets_in_text(text), redact_record_line(_line({"msg": text}))):
        assert "Abc12345" not in out
        assert other not in out, out


@pytest.mark.parametrize("written", [
    "Abc1d\\u0020ef2ghij", "Abc1d\\u00a0ef2ghij", "Abc1d\\u2028ef2ghij",
    "Abc1d\\u0022ef2ghij", "Abc1d\\u005cef2ghij", "Abc1d\\u0009ef2ghij",
])
def test_an_escape_of_a_space_or_a_quote_ends_a_value(written: str) -> None:
    """As the character itself does, in the structure too."""
    line = '{"password":"' + written + '"}'
    assert redact_record_line(line) == line
    assert redact_json_strings(json.loads(line)) == json.loads(line)


@pytest.mark.parametrize("count", [7, 8])
def test_a_surrogate_pair_counts_as_one_character(count: int) -> None:
    value = "Ab1" + "\U0001f511" * (count - 3)
    out = redact_record_line(_line({"password": value}))
    assert ("[REDACTED:password-field]" in out) is (count >= 8)


@pytest.mark.parametrize("record", [
    {"password": "Ab1" + "\u00e9" * 4},  # seven characters
    {"password": "\U0001f511" + "Ab1cde"},  # seven, one of them written as two escapes
    {"password": "\u043f\u0430\u0440\u043e\u043b\u044c\u043f\u0430\u0440\u043e"},  # no digit
    {"msg": "the password is stored in the caf\u00e9 vault"},
    {"msg": "token: \u4e2d\u6587\u4e2d\u6587\u4e2d\u6587\u4e2d\u6587"},
])
def test_what_is_no_secret_stays(record: dict[str, str]) -> None:
    line = _line(record)
    assert redact_record_line(line) == line


@pytest.mark.parametrize("unit", ["\\u00e9", "\\\\u00e9", "\\ud83d\\udd11", "\\", "\u00e9"])
# Without a digit and a letter before the run, the look-aheads for them fail.
@pytest.mark.parametrize("head", [
    '{"password":"Abc1', '{"password":"', '{"msg":"password=Abc1', '{"msg":"password=',
])
def test_time_follows_the_length(head: str, unit: str) -> None:
    def cost(size: int) -> float:
        line = head + unit * (size // len(unit)) + '"}'
        best = float("inf")
        for _ in range(2):
            start = time.process_time()
            redact_record_line(line)
            best = min(best, time.process_time() - start)
        return best

    small, large = cost(12_000), cost(96_000)
    assert large < 10, (small, large)
    assert large <= 24 * max(small, 0.05), (small, large)


def _php(record: object) -> str:
    """*record* as PHP's ``json_encode`` writes it: every ``/`` as ``\\/``."""
    return _line(record).replace("/", "\\/")


@pytest.mark.parametrize("value", [
    "Abc1def2/ghi3jkl4", "/Abc1def2ghi3", "Ab/cd/ef12gh", "Abc1def2ghi3/",
])
def test_an_escaped_slash_under_a_password_key_and_after_a_name(value: str) -> None:
    for record in ({"password": value}, {"msg": f"password={value} end"},
                   {"msg": json.dumps({"password": value}).replace("/", "\\/")}):
        out = redact_record_line(_php(record))
        for piece in value.split("/"):
            assert len(piece) < 4 or piece not in out, out
        json.loads(out)
    for record in ({"password": value}, {"msg": f"password={value} end"}):
        assert json.loads(redact_record_line(_php(record))) == redact_json_strings(record)


@pytest.mark.parametrize("record", [
    {"password": "/var/lib/app1/secret"}, {"password": "https://h.example/a1b2c3"},
    {"password": "./run/app1/token"}, {"msg": "password=/var/lib/app1/secret"},
    {"msg": "token=https://h.example/a1b2c3"}, {"msg": "token=git+ssh://h/a1b2c3"},
])
def test_a_path_or_a_url_with_escaped_slashes_stays(record: dict[str, str]) -> None:
    """As it does written plainly, and in the structure."""
    line = _php(record)
    assert redact_record_line(line) == line
    assert redact_json_strings(record) == record


def test_a_name_after_an_escaped_slash_goes_with_the_value() -> None:
    """A name right after a ``/`` is read by no rule, so the value must not stop before it."""
    record = {"msg": "password=Abc12345/token=Zyx98765wvu43"}
    out = redact_record_line(_php(record))
    assert "Zyx98765" not in out
    assert json.loads(out) == redact_json_strings(record)


@pytest.mark.parametrize("strategy", ["mask", "hash", "drop"])
@pytest.mark.parametrize("text", ["password=Abc12345\udcff", "password=abc\udcff12345678"])
def test_a_value_with_a_lone_surrogate_does_not_raise(text: str, strategy: str) -> None:
    """As a file name or an argument that is not UTF-8 reads."""
    out = redact_secrets_in_text(text, strategy)
    assert "Abc12345" not in out and "12345678" not in out


@pytest.mark.parametrize("ampersand", ["&", "\\u0026"])
def test_a_value_after_a_name_ends_at_an_ampersand_however_it_is_written(ampersand: str) -> None:
    """It separates the parameters of a query or a form. Under a password key it does not."""
    value = "Abcdef12" + ampersand + "Zz99Qq77"
    out = redact_secrets_in_text(f"password={value}")
    assert out == f"password=[REDACTED:named-secret-value]{ampersand}Zz99Qq77"
    assert redact_record_line('{"password":"' + value + '"}') == (
        '{"password":"[REDACTED:password-field]"}'
    )


# URLs and bearer tokens, the same text with every `/` written as `\/`. Made up, in pieces.
_PART = "Zq8kfm2" + "Lx9vRt5Wq"
_SLASHED = "Zq8kfm2/Lx9vRt5/WqPm4Ks7"
_AT_HOST = "@" + "db.example.org"
_WITH_SLASHES = {
    "database password": f"postgres://app:{_PART}{_AT_HOST}:5432/x",
    "password with slashes": f"redis://:{_SLASHED}{_AT_HOST}:6379",
    "password after a slash": f"postgres://app:/{_PART}{_AT_HOST}/x",
    "web password": f"see https://bob:{_PART}{_AT_HOST}/a now",
    "token as the user": f"https://{_PART}4567ghij{_AT_HOST}/a",
    "encoded at sign": f"https://bob:{_PART}%40db.example.org/a",
    "query parameter": f"https://db.example.org/a/b?sig={_SLASHED}&x=1",
    "encoded parameter": f"https://db.example.org/cb?next=/a%3Fsig%3D{_SLASHED}",
    "bearer header": f"Authorization: Bearer {_SLASHED}",
    "bearer header, slash first": f"Authorization: Bearer /{_PART}8pLm2",
    "bare bearer": f"got bearer {_SLASHED} ok",
}


def _escaped(text: str) -> str:
    return text.replace("/", "\\/")


@pytest.mark.parametrize("text", _WITH_SLASHES.values(), ids=_WITH_SLASHES)
def test_escaped_slashes_do_not_keep_a_url_or_bearer_secret(text: str) -> None:
    """As the same text is masked when written plainly."""
    masked = redact_secrets_in_text(text)
    assert "[REDACTED:" in masked
    assert redact_secrets_in_text(_escaped(text)) == _escaped(masked)
    # The writer of the record escaped the slashes, and a text in the record holds them.
    for line in (_php({"o": text}), _line({"o": _escaped(text)})):
        out = redact_record_line(line)
        assert json.loads(out)["o"].replace("\\/", "/") == masked, out
    assert redact_json_strings({"o": _escaped(text)}) == {"o": _escaped(masked)}


@pytest.mark.parametrize("text", [
    "https://db.example.org:8080/a/b", "https://db.example.org/@scope/pkg",
    "git+ssh://git@db.example.org:org/repo@v1", "the bearer/holder of it",
])
def test_a_url_without_a_secret_stays_with_escaped_slashes(text: str) -> None:
    assert redact_secrets_in_text(text) == text
    assert redact_secrets_in_text(_escaped(text)) == _escaped(text)
