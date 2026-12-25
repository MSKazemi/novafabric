"""A decoding error kept behind one of ours holds none of the file it is about.

``UnicodeDecodeError`` keeps all the bytes it was given and shows them in its ``repr``,
so a reporter that writes down the whole chain wrote down the capsule or the config.
"""

from __future__ import annotations

import ast
import json
from base64 import b64encode
from collections.abc import Callable
from pathlib import Path

import pytest

from novafabric._capsule_fs import (
    CapsuleRequiredFileError,
    read_capsule_text,
    read_required_capsule_text,
)
from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest
from novafabric._decode_error import decode_utf8, without_document
from novafabric._token_env import UnusableTokenError
from novafabric.compliance.audit.loader import ProfileValidationError, _parse_profile_yaml
from novafabric.cost.pricing_catalog import PricingCatalogError, load_catalog_file
from novafabric.masking._models import MaskingConfigError, load_masking_config
from novafabric.mcp_scanner.scanner import ManifestError, RiskScanner
from novafabric.replay._intervention import InterventionSpecError, load_intervention_spec
from novafabric.serve.auth import read_stored_token
from novafabric.serve.capsule_loader import ManifestFormatError, load_capsule_manifest
from novafabric.trust._rfc3161 import TimestampError, add_rfc3161_timestamp
from novafabric.trust.novaseal.envelope import EnvelopeError, extract_payload
from novafabric.viewer.view import CapsuleViewError, _load_manifest

SRC = Path(__file__).resolve().parents[1] / "src" / "novafabric"
WORD = "wordthatisinthefile"
DAMAGED = f"run_id: {WORD}\n".encode() + b"a: \xff\n" + WORD.encode()


def _chain(exc: BaseException) -> list[BaseException]:
    """*exc* and every error behind it, also one that ``from None`` hides."""
    found: list[BaseException] = []
    todo: list[BaseException | None] = [exc]
    while todo:
        item = todo.pop()
        if item is not None and item not in found:
            found.append(item)
            todo += [item.__cause__, item.__context__]
    return found


def _assert_holds_nothing(exc: BaseException) -> None:
    chain = _chain(exc)
    assert any(isinstance(item, UnicodeDecodeError) for item in chain)
    for item in chain:
        held = item.object if isinstance(item, UnicodeDecodeError) else b""
        assert WORD not in f"{item} {item!r} {item.args}" and WORD.encode() not in held


def _in_file(name: str, read: Callable[[Path], object]) -> Callable[[Path], object]:
    def run(folder: Path) -> object:
        (folder / name).write_bytes(DAMAGED)
        return read(folder)

    return run


def _sealed(folder: Path) -> object:
    (folder / ".seal").mkdir()
    payload = json.dumps({"payload": b64encode(DAMAGED).decode()})
    (folder / ".seal" / "manifest.dsse").write_text(payload, encoding="utf-8")
    return read_capsule_manifest(folder)


READERS: dict[str, tuple[Callable[[Path], object], type[Exception]]] = {
    "capsule.yaml": (_in_file("capsule.yaml", read_capsule_manifest), CapsuleManifestError),
    "capsule.json": (_in_file("capsule.json", read_capsule_manifest), CapsuleManifestError),
    "signed manifest": (_sealed, CapsuleManifestError),
    "envelope": (lambda _: extract_payload(DAMAGED), EnvelopeError),
    "capsule text": (_in_file("a", lambda d: read_capsule_text(d, "a")), UnicodeDecodeError),
    "required text": (
        _in_file("a", lambda d: read_required_capsule_text(d, "a", operation="x", errors="strict")),
        CapsuleRequiredFileError,
    ),
    "viewer": (_in_file("capsule.yaml", _load_manifest), CapsuleViewError),
    "dashboard": (_in_file("capsule.yaml", load_capsule_manifest), ManifestFormatError),
    "masking config": (
        _in_file("m.yaml", lambda d: load_masking_config(d / "m.yaml")),
        MaskingConfigError,
    ),
    "price list": (
        _in_file("p.yaml", lambda d: load_catalog_file(d / "p.yaml")),
        PricingCatalogError,
    ),
    "control profile": (
        _in_file("c.yaml", lambda d: _parse_profile_yaml(d / "c.yaml")),
        ProfileValidationError,
    ),
    "intervention": (
        _in_file("i.yaml", lambda d: load_intervention_spec(d / "i.yaml")),
        InterventionSpecError,
    ),
    "serve token": (_in_file("t", lambda d: read_stored_token(d / "t")), UnusableTokenError),
    "tool manifest": (
        _in_file("t.json", lambda d: RiskScanner().scan_file(d / "t.json")),
        ManifestError,
    ),
}


@pytest.mark.parametrize("reader", READERS)
def test_the_error_of_a_reader_holds_nothing_of_the_file(tmp_path: Path, reader: str) -> None:
    read, error = READERS[reader]
    with pytest.raises(error) as info:
        read(tmp_path)
    _assert_holds_nothing(info.value)


@pytest.mark.parametrize(
    "raw", [b"ab\xffcd", b"ab\xe2\x82", b"\xff", "é".encode("latin-1") * 3, b"ab\xf0\x9f\x98"]
)
def test_the_message_and_the_place_stay_the_same(raw: bytes) -> None:
    with pytest.raises(UnicodeDecodeError) as plain:
        raw.decode("utf-8")
    with pytest.raises(UnicodeDecodeError) as ours:
        decode_utf8(raw)

    assert str(ours.value) == str(plain.value)
    for name in ("encoding", "start", "end", "reason"):
        assert getattr(ours.value, name) == getattr(plain.value, name)


def test_text_and_other_errors_are_left_alone() -> None:
    assert decode_utf8("é".encode()) == "é"
    assert decode_utf8(b"a\xff", "replace") == "a\ufffd"
    other = ValueError("a", 1)
    assert without_document(other) is other and other.args == ("a", 1)


@pytest.mark.parametrize("url", ["https://u:{}/x@tsa.example/", "https://u:{}#@tsa.example/"])
def test_the_error_of_a_timestamp_url_holds_no_password(url: str) -> None:
    with pytest.raises(TimestampError, match="the TSA URL is not valid") as info:
        add_rfc3161_timestamp(b"x", url.format(WORD))
    for item in _chain(info.value):
        assert WORD not in f"{item} {item!r} {item.args}"


def _calls(nodes: list[ast.stmt]) -> set[str]:
    return {
        call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
        for node in nodes
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
    }


def _kept_whole(source: str) -> list[int]:
    """Lines that raise an error of ours with the decoding error, as it is, behind it."""
    lines = []
    for block in ast.walk(ast.parse(source)):
        if not isinstance(block, ast.Try):
            continue
        tried = _calls(block.body)
        for handler in block.handlers:
            caught = {
                node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
                for node in ast.walk(handler.type or ast.Name("BaseException"))
            }
            decodes = caught & {"UnicodeDecodeError", "UnicodeError"} or (
                "ValueError" in caught and tried & {"decode", "read_text"}
            )
            if not decodes or "decode_utf8" in tried or "without_document" in _calls(handler.body):
                continue
            lines += [
                node.lineno
                for node in ast.walk(handler)
                if isinstance(node, ast.Raise) and node.exc is not None
            ]
    return lines


def test_no_error_in_the_source_keeps_a_decoding_error_whole() -> None:
    """``raise ... from without_document(exc)``, or read with ``decode_utf8``.

    Not asked of the commands in ``cli/``: their error ends as one line and an exit code.
    """
    files = [path for path in SRC.rglob("*.py") if path.relative_to(SRC).parts[0] != "cli"]
    assert len(files) > 500
    found = {
        str(path.relative_to(SRC)): lines
        for path in files
        if (lines := _kept_whole(path.read_text(encoding="utf-8")))
    }
    assert found == {}


def test_the_search_sees_what_it_looks_for() -> None:
    body = "try:\n    x = p.read_text()\nexcept {0} as exc:\n    raise E('a') from {1}\n"
    assert _kept_whole(body.format("UnicodeDecodeError", "exc")) == [4]
    assert _kept_whole(body.format("(OSError, ValueError)", "None")) == [4]
    assert _kept_whole(body.format("UnicodeDecodeError", "without_document(exc)")) == []
    assert _kept_whole(body.format("OSError", "exc")) == []
