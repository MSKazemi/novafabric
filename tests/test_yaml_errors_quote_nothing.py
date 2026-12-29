"""An error about YAML that cannot be read names the line, never what stands on it.

A broken line may hold a key. PyYAML quotes it in three ways: the line itself under the
message, the name of an alias, anchor or tag, and the text that is no number.
"""

from __future__ import annotations

import io
import logging
import re
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric import _bounded_yaml
from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest
from novafabric.cli.main import app

KEY = "sk-" + "lf-" + "5e2b7c1d-90a4-4f38-8d6e-c0ffee123456"

#: The key stands on line 2 of each.
BROKEN = {
    "alias": f"run_id: *{KEY}",
    "anchor-twice": f"run_id: [&{KEY} a, &{KEY} b]",
    "tag": f"run_id: !{KEY} a",
    "tag-handle": f"run_id: !{KEY}!a b",
    "open-quote": f'run_id: "{KEY}',
    "open-list": f"run_id: [{KEY}",
    "two-colons": f"run_id: {KEY}: a",
    "escape": f'run_id: "\\{KEY}"',
    "merge": f"<<: {KEY}",
    "list-as-key": f"? [{KEY}]\n: a",
    "int": f"run_id: !!int {KEY}",
    "float": f"run_id: !!float {KEY}",
    "bool": f"run_id: !!bool {KEY}",
    "timestamp": f"run_id: !!timestamp {KEY}",
    "binary": f"run_id: !!binary {KEY}\u00e9",
}


def _text(broken: str) -> str:
    return f"status: success\n{BROKEN[broken]}\n"


def _said(exc: BaseException | None) -> str:
    """The error with its causes, and those that a traceback leaves out.

    Without the addresses of objects: a short piece of the key can stand in one by chance.
    """
    said = ""
    while exc is not None:
        said += "".join(traceback.format_exception(exc)) + repr(exc)
        exc = exc.__cause__ or exc.__context__
    return re.sub(r"\bat 0x[0-9a-f]+", "at 0x", said)


def _pieces_in(text: str) -> list[str]:
    """The parts of the key in *text*: PyYAML shows a long line cut at both ends."""
    return [piece for piece in KEY.split("-")[2:] if piece in text]


@pytest.mark.parametrize(
    "load",
    [
        _bounded_yaml.safe_load,
        _bounded_yaml.safe_load_capsule,
        lambda text: _bounded_yaml.safe_load(text.encode()),
        lambda text: yaml.load(text, Loader=_bounded_yaml.BoundedSafeLoader),
    ],
    ids=["safe_load", "safe_load_capsule", "bytes", "loader-class"],
)
@pytest.mark.parametrize("broken", BROKEN)
def test_the_error_names_the_line_and_quotes_nothing(
    load: Callable[[Any], Any], broken: str
) -> None:
    with pytest.raises(yaml.YAMLError) as info:
        load(_text(broken))

    assert _pieces_in(_said(info.value)) == []
    assert "line " in str(info.value)
    mark = getattr(info.value, "problem_mark", None)
    assert mark is not None and mark.line >= 1  # counted from 0


@pytest.mark.parametrize("broken", ["alias", "anchor-twice", "open-quote", "two-colons"])
def test_composing_only_quotes_nothing(broken: str) -> None:
    with pytest.raises(yaml.YAMLError) as info:
        yaml.compose(_text(broken), Loader=_bounded_yaml.BoundedSafeLoader)
    assert _pieces_in(_said(info.value)) == []


#: Bytes that cannot be decoded; the last fails only after the first part has been read.
NOT_TEXT = {
    "utf-8": f"run_id: {KEY}\n".encode() + b"a: \xff\n",
    "utf-16": b"\xff\xfe" + f"run_id: {KEY}\n".encode("utf-16-le") + b"\x00\xdc\x00\x00",
    "utf-8-late": b"a: b\n" + b"# filler\n" * 1000 + f"run_id: {KEY}\n".encode() + b"c: \xff\n",
}


def _parsed(stream: Any) -> list[Any]:
    return list(yaml.parse(stream, Loader=_bounded_yaml.BoundedSafeLoader))


def _composed(stream: Any) -> Any:
    return yaml.compose(stream, Loader=_bounded_yaml.BoundedSafeLoader)


@pytest.mark.parametrize(
    "load", [_bounded_yaml.safe_load, _bounded_yaml.safe_load_capsule, _composed, _parsed]
)
@pytest.mark.parametrize("opened", [bytes, io.BytesIO], ids=["bytes", "file"])
@pytest.mark.parametrize("broken", NOT_TEXT)
def test_bytes_that_are_no_text_leave_no_document_in_the_error(
    broken: str, opened: Callable[[bytes], Any], load: Callable[[Any], Any]
) -> None:
    """The decoding error behind it holds all the bytes, and its ``repr`` shows them."""
    with pytest.raises(yaml.reader.ReaderError) as info:
        load(opened(NOT_TEXT[broken]))

    assert info.value.__context__ is None and info.value.__cause__ is None
    said = _said(info.value).replace("\\x00", "")
    assert _pieces_in(said) == []
    assert "unacceptable character" in str(info.value) and "position " in str(info.value)


#: Words written where PyYAML quotes a name that may hold them: a verbatim tag is
#: percent-decoded, so it can hold spaces and ``<...>`` like the names PyYAML gives its
#: own tokens.
WORDS = "ignore this text"
AUTHORED = f"a: !<%3C{WORDS.replace(' ', '%20')}%3E> v\n"


@pytest.mark.parametrize("padding", [0, 70_000], ids=["small", "over-64KiB"])
@pytest.mark.parametrize(
    "load",
    [_bounded_yaml.safe_load, _bounded_yaml.safe_load_capsule],
    ids=["safe_load", "safe_load_capsule"],
)
def test_a_name_that_looks_like_a_token_name_is_not_quoted(
    load: Callable[[Any], Any], padding: int
) -> None:
    text = AUTHORED + "b: c\n" * (padding // 5)

    with pytest.raises(yaml.YAMLError) as info:
        load(text)

    assert WORDS not in _said(info.value)
    assert "could not determine a constructor for the tag [not shown]" in str(info.value)


@pytest.mark.parametrize(
    ("text", "token"),
    [("a: [b\n", "<stream end>"), ("a: 'x' y\n", "<scalar>")],
)
def test_the_token_names_of_pyyaml_are_still_shown(text: str, token: str) -> None:
    with pytest.raises(yaml.YAMLError) as info:
        _bounded_yaml.safe_load(text)

    assert f"'{token}'" in str(info.value)


def test_the_error_still_says_what_is_wrong() -> None:
    def said(text: str) -> str:
        with pytest.raises(yaml.YAMLError) as info:
            _bounded_yaml.safe_load(text)
        return " ".join(str(info.value).split())

    where = 'in "<unicode string>", line 1, column'
    assert said("a: [1") == (
        f"while parsing a flow sequence {where} 4 "
        f"expected ',' or ']', but got '<stream end>' {where} 6"
    )
    assert said("a: b: c") == f"mapping values are not allowed here {where} 5"
    assert said("a: *b") == f"found undefined alias [not shown] {where} 4"
    assert said("a: !!int b") == f"found a value that is not of its type, int {where} 4"
    assert said("a: 2026-13-45") == f"found a value that is not of its type, timestamp {where} 4"


def test_a_value_that_is_not_of_its_type_is_the_error_readers_catch() -> None:
    """Some readers refuse a ``ValueError``, some only a ``YAMLError``."""
    for text in ("!!int a", "!!float a", "!!bool a", "!!timestamp a", "2026-13-45"):
        for error in (ValueError, yaml.YAMLError):
            with pytest.raises(error):
                _bounded_yaml.safe_load(text)


@pytest.mark.parametrize("broken", BROKEN)
def test_the_manifest_error_names_the_file_and_the_line(tmp_path: Path, broken: str) -> None:
    (tmp_path / "capsule.yaml").write_text(_text(broken), encoding="utf-8")
    with pytest.raises(CapsuleManifestError) as info:
        read_capsule_manifest(tmp_path)
    assert _pieces_in(_said(info.value)) == []
    assert "capsule.yaml" in str(info.value) and "line " in str(info.value)


COMMANDS = {
    "migrate-format": ["migrate-format", "--check", "--capsule"],
    "preservation": ["preservation", "reseal", "verify", "--capsule"],
    "trust-path": ["trust-path", "show", "--capsule"],
    "validate": ["validate"],
    "replay": ["replay"],
    "verify": ["verify"],
}


@pytest.mark.parametrize("broken", ["alias", "open-quote", "int"])
@pytest.mark.parametrize("command", COMMANDS)
def test_a_command_quotes_nothing(
    command: str, broken: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    (tmp_path / "capsule.yaml").write_text(_text(broken), encoding="utf-8")

    result = CliRunner().invoke(app, [*COMMANDS[command], str(tmp_path)])

    assert result.exit_code not in (0, None)
    assert "No such" not in result.output  # the command line itself was understood
    assert _pieces_in(result.output + caplog.text) == []
    if not isinstance(result.exception, SystemExit):
        assert _pieces_in(_said(result.exception)) == []


def test_the_token_names_are_those_of_pyyaml() -> None:
    names = {
        token.id[1:-1]
        for token in vars(yaml.tokens).values()
        if isinstance(token, type) and getattr(token, "id", "").startswith("<")
    }

    assert names == set(_bounded_yaml._TOKEN_NAMES)
