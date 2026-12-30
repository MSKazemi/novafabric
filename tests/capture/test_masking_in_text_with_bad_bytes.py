"""A log or text document with a few bytes that are not text is also read by the name rules,
and a quoted API key is masked.

Any other file that is not clean UTF-8 is handled as a binary: it stays byte for byte, and a
key still drops it.
"""

from __future__ import annotations

import hashlib
import io
import json
import pickle
import sqlite3
import struct
import tarfile
import zipfile
from pathlib import Path

import pytest

from novafabric.capture import secrets
from novafabric.capture.secrets import (
    SecretScannerV0,
    redact_json_strings,
    redact_secrets_in_text,
    rules_newer_than,
)

RUN_ID = "01HX0000000000000000000000"
_VALUE = "Zx9" + "fakeValue42qq"
_LINE = b"DB_PASSWORD=" + _VALUE.encode() + b"\n"
_MASKED = b"DB_PASSWORD=[REDACTED:named-secret-value]\n"


def _scan(root: Path, ref: str, data: bytes) -> tuple[bytes | None, dict[str, object]]:
    out = root / ref
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    scanner = SecretScannerV0(capsule_dir=root, run_id=RUN_ID)
    proof = scanner.residual_scan(scanner.scan_and_redact())
    assert proof["residual_check"]["residual_findings"] == 0
    return (out.read_bytes() if out.exists() else None), proof


@pytest.mark.parametrize("large", [False, True])
@pytest.mark.parametrize(
    "ref", ["outputs/stdout.txt", "outputs/stderr.txt", "outputs/app.log", "inputs/a.env"]
)
@pytest.mark.parametrize("before", [b"caf\xe9\n", b"a\x00b\n", b"\x93quoted\x94 \xff\n"])
def test_a_bad_byte_does_not_hide_a_named_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: bytes, ref: str, large: bool
) -> None:
    if large:
        monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 8)
    after, proof = _scan(tmp_path, ref, before + _LINE + b"\xe9 end\n")
    # Every other byte is as it was.
    assert after == before + _MASKED + b"\xe9 end\n"
    assert [f["rule_id"] for f in proof["findings"]] == ["named-secret-value"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("name", ["outputs/a.json", "outputs/a.yaml"])
def test_a_document_with_a_bad_byte_is_masked(tmp_path: Path, name: str) -> None:
    data = b'{"note": "caf\xe9", "password": "' + _VALUE.encode() + b'"}\n'
    after, _ = _scan(tmp_path, name, data)
    assert after is not None
    assert _VALUE.encode() not in after
    assert b"caf\xe9" in after


@pytest.mark.parametrize(
    ("opening", "closing"), [(b"\x93", b"\x94"), (b"\x91", b"\x92")]
)
@pytest.mark.parametrize("name", [b"password = ", b"password: "])
def test_a_value_in_cp1252_curly_quotes_is_masked_and_the_quotes_stay(
    tmp_path: Path, name: bytes, opening: bytes, closing: bytes
) -> None:
    data = b"caf\xe9 \"a\"\n" + name + opening + _VALUE.encode() + closing + b"\n"
    after, proof = _scan(tmp_path, "outputs/stdout.txt", data)
    assert after == data.replace(_VALUE.encode(), b"[REDACTED:named-secret-value]")
    assert [f["rule_id"] for f in proof["findings"]] == ["named-secret-value"]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("bom", "codec"), [(b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")]
)
def test_utf16_text_with_a_byte_order_mark_is_masked_in_its_encoding(
    tmp_path: Path, bom: bytes, codec: str
) -> None:
    data = bom + _LINE.decode().encode(codec)
    after, proof = _scan(tmp_path, "outputs/stdout.txt", data)
    assert after == bom + _MASKED.decode().encode(codec)
    assert [f["rule_id"] for f in proof["findings"]] == ["named-secret-value"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
def test_utf16_text_without_a_byte_order_mark_is_masked_in_its_encoding(
    tmp_path: Path, codec: str
) -> None:
    text = "starting\r\n" + _LINE.decode() + "done\r\n"
    after, proof = _scan(tmp_path, "outputs/stdout.txt", text.encode(codec))
    assert after == text.replace(_VALUE, "[REDACTED:named-secret-value]").encode(codec)
    assert [f["rule_id"] for f in proof["findings"]] == ["named-secret-value"]  # type: ignore[attr-defined]


def test_small_integers_that_read_as_utf16_stay_byte_for_byte(tmp_path: Path) -> None:
    data = struct.pack("<200H", *range(1, 201))
    after, proof = _scan(tmp_path, "outputs/table.txt", data)
    assert after == data
    assert proof["findings"] == []


def test_utf16_text_with_nothing_to_mask_stays_byte_for_byte(tmp_path: Path) -> None:
    data = b"\xff\xfe" + "nothing here\n".encode("utf-16-le")
    after, proof = _scan(tmp_path, "outputs/stdout.txt", data)
    assert after == data
    assert proof["findings"] == []


def test_a_value_with_a_bad_byte_is_masked_whole(tmp_path: Path) -> None:
    after, proof = _scan(tmp_path, "outputs/stdout.txt", b"DB_PASSWORD=p\xe4ss" + _LINE[12:])
    assert after == _MASKED
    (finding,) = proof["findings"]  # type: ignore[misc]
    assert finding["byte_length"] == len(b"p\xe4ss") + len(_VALUE)


def test_a_byte_that_is_no_letter_ends_a_value(tmp_path: Path) -> None:
    rest = b"\xb7\xb7IMPORTANT build 7 failed\x85\n"
    after, proof = _scan(tmp_path, "outputs/stdout.txt", _LINE[:-1] + rest)
    assert after == _MASKED[:-1] + rest
    (finding,) = proof["findings"]  # type: ignore[misc]
    assert finding["byte_length"] == len(_VALUE)


def test_a_name_split_by_a_colour_code_is_masked(tmp_path: Path) -> None:
    data = b"caf\xe9\nDB_PASS\x1b[0mWORD=" + _VALUE.encode() + b"\n"
    after, _ = _scan(tmp_path, "outputs/stdout.txt", data)
    assert after is not None
    assert _VALUE.encode() not in after


@pytest.mark.parametrize("ref", ["outputs/blob", "env.lock", "outputs/a.bin"])
def test_a_file_not_named_as_text_is_left(tmp_path: Path, ref: str) -> None:
    after, _ = _scan(tmp_path, ref, b"caf\xe9\n" + _LINE)
    assert after == b"caf\xe9\n" + _LINE


def _tar() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        info = tarfile.TarInfo("a.env")
        info.size = len(_LINE)
        tar.addfile(info, io.BytesIO(_LINE))
    return out.getvalue()


def _stored_zip() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("a.env", _LINE)
    return out.getvalue()


def _sqlite() -> bytes:
    database = sqlite3.connect(":memory:")
    database.execute("create table t (v text)")
    database.execute("insert into t values (?)", (_LINE.decode() * 500,))
    database.commit()
    data = database.serialize()
    database.close()
    return data


_HOLDERS = {
    "tar": _tar(),
    "stored zip": _stored_zip(),
    "pickle": pickle.dumps({"env": _LINE.decode() * 3}, protocol=4),
    "sqlite": _sqlite(),
    "parquet": b"PAR1\x15\xc0" + _LINE + b"PAR1",
    "pdf": b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\nstream\n" + _LINE + b"endstream\n",
    "npy": b"\x93NUMPY\x01\x00" + _LINE,
    "length-prefixed": struct.pack("<I", len(_LINE)) + _LINE + b"\xff",
    "tar after a log line": b"packing\n" + _tar(),
    "pickle after a log line": b"dumping\n" + pickle.dumps(_LINE.decode() * 3, protocol=4),
}


@pytest.mark.parametrize("large", [False, True])
@pytest.mark.parametrize("ref", ["outputs/blob", "outputs/stdout.txt"])
@pytest.mark.parametrize("kind", sorted(_HOLDERS))
def test_a_binary_that_holds_a_named_line_stays_byte_for_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, ref: str, large: bool
) -> None:
    if large:
        monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 8)
    after, proof = _scan(tmp_path, ref, _HOLDERS[kind])
    assert after == _HOLDERS[kind]
    assert proof["findings"] == []


_DIGEST = hashlib.sha256(b"x").hexdigest().encode()
_KEY_ID = ("ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8").encode()
#: Binaries with no header that tells what they are. Each holds a run that a shape-only rule
#: matches, so reading one by those rules would rewrite it.
_BINARIES = {
    "nearly all text": b"\n\x80\x01" + (b"digest " + _DIGEST + b" ") * 40,
    "length-prefixed": b"".join(b"\xd9\x40" + _DIGEST for _ in range(40)),
    "16-bit samples": b"\x08\x00" * 100_000 + _DIGEST,
    "control-heavy": b"\x00\x08\x1b\x01" * 100_000,
    "nearly all text, over the scan limit": b"\x00" + b"\x08a" * 200_000,
    "named value among many bad bytes": bytes(range(256)) * 4 + b"\n" + _LINE,
}


@pytest.mark.parametrize("ref", ["outputs/blob", "outputs/stdout.txt", "inputs/frame.raw"])
@pytest.mark.parametrize("kind", sorted(_BINARIES))
def test_a_binary_with_no_key_is_left_as_it_is(tmp_path: Path, kind: str, ref: str) -> None:
    after, proof = _scan(tmp_path, ref, _BINARIES[kind])
    assert after == _BINARIES[kind]
    assert proof["findings"] == []
    assert proof["targets"][-1]["binary"] is True  # type: ignore[index]


@pytest.mark.parametrize("large", [False, True])
@pytest.mark.parametrize("before", [b"caf\xe9\n", b"a\x00b\n"])
def test_a_key_still_drops_a_file_with_a_bad_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: bytes, large: bool
) -> None:
    """Also what no rule reads beside the key is gone with it."""
    if large:
        monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 8)
    data = before + b"DB_PWD=" + _VALUE.encode() + b"\n" + _KEY_ID + b"\n"
    after, proof = _scan(tmp_path, "outputs/stdout.txt", data)
    assert after is None
    assert [f["rule_id"] for f in proof["findings"]] == ["github-token"]  # type: ignore[attr-defined]


def test_nul_separated_lines_are_masked(tmp_path: Path) -> None:
    env = b"".join(b"NAME_%d=/usr/local/some/dir/value\x00" % i for i in range(60))
    after, _ = _scan(tmp_path, "outputs/stdout.txt", env + _LINE)
    assert after == env + _MASKED


@pytest.mark.parametrize(
    "text",
    ['{{"api_key": "{}"}}', "{{'api_key': '{}'}}", '"apiKey": "{}"',
     '{{"x-api-key": "{}", "b": 1}}', '{{"OPENAI_API_KEY": "{}"}}'],
)
def test_a_quoted_api_key_is_masked(text: str) -> None:
    assert redact_secrets_in_text(text.format(_VALUE)) == text.format(
        "[REDACTED:api-key-field]"
    )


def test_an_api_key_is_masked_alike_in_text_and_structure() -> None:
    record = {"api_key": _VALUE, "nested": {"apiKey": _VALUE}}
    assert redact_json_strings(record) == json.loads(redact_secrets_in_text(json.dumps(record)))
    assert "api-key-field" in rules_newer_than("0.15.7")
    assert redact_json_strings(record, pack="0.15.7") == record


@pytest.mark.parametrize("record", [
    {"max_tokens": 100000},
    {"api_key": None},
    {"api_key": "${VAR}"},
    {"api_key": "${OPENAI_API_KEY_2}"},
    {"api_key": "$OPENAI_API_KEY_2"},
    {"api_key": "{{api_key_1}}"},
    {"api_key": "<your-api-key-1>"},
    {"api_key": "%API_KEY_1%"},
    {"api_key": "os.environ/OPENAI_API_KEY_2"},
    {"api_key": "AZURE_OPENAI_API_KEY_2"},
    {"api_key": "env:OPENAI_KEY_1"},
    {"api_key": "your-api-key-123"},
    {"api_key": "required"},
    {"api_key": {"type": "string", "minLength": 8}},
    {"api_key_id": _VALUE},
    {"api_key_env": _VALUE},
    {"secret": _VALUE},
    {"token": _VALUE},
])
def test_what_is_no_api_key_is_left(record: dict[str, object]) -> None:
    line = json.dumps(record)
    assert redact_secrets_in_text(line) == line
    assert redact_json_strings(record) == record


def test_a_file_longer_than_a_window_is_masked_in_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets, "_STREAM_WINDOW_BYTES", 1 << 17)
    before = b"caf\xe9 \xb7 line\n" * 20_000
    after, proof = _scan(tmp_path, "outputs/stdout.txt", before + _LINE)
    assert after == before + _MASKED
    assert [f["rule_id"] for f in proof["findings"]] == ["named-secret-value"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("bad", [b"", b"caf\xe9\n"])
def test_a_named_value_on_a_segment_cut_of_a_large_file_is_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: bytes
) -> None:
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 8)
    monkeypatch.setattr(secrets, "_STREAM_WINDOW_BYTES", 4096)
    monkeypatch.setattr(secrets, "_STREAM_OVERLAP_BYTES", 256)
    line = b"abc def ghi jkl\n"
    # The first segment ends near 4096 - 256: move the value across that place.
    for offset in range(3800, 3880):
        head = bad + line * ((offset - len(bad)) // len(line))
        head += b"x" * (offset - len(head) - 1) + b" "
        after, _ = _scan(tmp_path, "outputs/stdout.txt", head + _LINE + line * 500)
        assert after == head + _MASKED + line * 500, offset


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("bom", [False, True], ids=["no_mark", "mark"])
@pytest.mark.parametrize("cut", ["odd_byte", "lone_surrogate"])
def test_utf16_text_that_does_not_decode_cleanly_is_masked_and_keeps_its_bytes(
    tmp_path: Path, codec: str, bom: bool, cut: str
) -> None:
    mark = "\ufeff".encode(codec) if bom else b""
    before, after_ = "a line of an ordinary log\n", "and one more line of it\n"
    if cut == "odd_byte":
        extra = b"x"  # a log cut in the middle of a character
    else:
        after_ += "\ud800 half a character\n"
        extra = b""

    def written(value_line: str) -> bytes:
        text = before + value_line + after_
        return mark + text.encode(codec, "surrogatepass") + extra

    after, proof = _scan(tmp_path, "outputs/stdout.txt", written(_LINE.decode()))

    assert after == written(_MASKED.decode())
    assert [f["rule_id"] for f in proof["findings"]] == ["named-secret-value"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("secret_in_plain_part", [False, True], ids=["utf16", "both"])
@pytest.mark.parametrize("lines", [1, 40], ids=["short_tail", "long_tail"])
def test_utf16_appended_to_a_log_that_starts_as_plain_text_is_masked(
    tmp_path: Path, codec: str, secret_in_plain_part: bool, lines: int
) -> None:
    plain = b"a plain line\n" * 3
    masked_plain = plain
    if secret_in_plain_part:
        plain, masked_plain = plain + _LINE, plain + _MASKED
    rest = "a line of the other program\n" * lines

    after, _ = _scan(
        tmp_path, "outputs/stdout.txt", plain + (rest + _LINE.decode()).encode(codec)
    )

    assert after == masked_plain + (rest + _MASKED.decode()).encode(codec)


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("bom", [False, True], ids=["no_mark", "mark"])
@pytest.mark.parametrize("cut", [b"", b"and it goes on"], ids=["lines", "cut_line"])
def test_plain_text_appended_after_utf16_text_that_holds_a_value_is_read_too(
    tmp_path: Path, codec: str, bom: bool, cut: bytes
) -> None:
    mark = "\ufeff".encode(codec) if bom else b""
    text = "a line of the other program\n" * 40

    def written(line: bytes) -> bytes:
        return mark + (text + line.decode()).encode(codec) + line + cut

    after, proof = _scan(tmp_path, "outputs/stdout.txt", written(_LINE))

    assert after == written(_MASKED)
    assert len(proof["findings"]) == 2  # type: ignore[arg-type]


_PLAIN_LINE = b"password=" + _VALUE.encode() + b"\n"
_PLAIN_MASKED = b"password=[REDACTED:named-secret-value]\n"


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("bom", [False, True], ids=["no_mark", "mark"])
@pytest.mark.parametrize("script", ["cyrillic", "emoji"])
def test_plain_text_appended_after_utf16_text_with_no_value_is_read(
    tmp_path: Path, codec: str, bom: bool, script: str
) -> None:
    mark = "\ufeff".encode(codec) if bom else b""
    if script == "emoji":
        text = "a line of the other program\n" * 40 + "done \U0001f600\n"
    elif bom:
        text = "строка другой программы\n" * 40
    else:  # without a mark, only mostly Latin text is seen to be UTF-16
        text = "a line of the other program\n" * 40 + "готово\n"
    written = mark + text.encode(codec)

    after, proof = _scan(tmp_path, "outputs/stdout.txt", written + _PLAIN_LINE)

    assert after == written + _PLAIN_MASKED
    assert [f["rule_id"] for f in proof["findings"]] == ["named-secret-value"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("bom", [False, True], ids=["no_mark", "mark"])
@pytest.mark.parametrize("secret_before", [False, True], ids=["appended_only", "both"])
def test_plain_text_appended_after_utf16_text_cut_inside_a_character_is_read(
    tmp_path: Path, codec: str, bom: bool, secret_before: bool
) -> None:
    mark = "\ufeff".encode(codec) if bom else b""
    # One byte of the last character was written: its first byte in that byte order.
    half = "z".encode(codec)[:1]
    text = "a line of the other program\n" * 40
    masked_text = text
    if secret_before:
        text, masked_text = text + _PLAIN_LINE.decode(), text + _PLAIN_MASKED.decode()

    after, proof = _scan(
        tmp_path, "outputs/stdout.txt", mark + text.encode(codec) + half + _PLAIN_LINE
    )

    assert after == mark + masked_text.encode(codec) + half + _PLAIN_MASKED
    assert len(proof["findings"]) == 1 + secret_before  # type: ignore[arg-type]
