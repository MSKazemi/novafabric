"""A file with very few bytes that are not text is also read by the name rules, and a quoted
API key is masked.

Any other file that is not clean UTF-8 is handled as a binary, and a key still drops one.
"""

from __future__ import annotations

import hashlib
import json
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


@pytest.mark.parametrize("name", ["outputs/a.json", "outputs/a.yaml", "env.lock"])
def test_a_document_with_a_bad_byte_is_masked(tmp_path: Path, name: str) -> None:
    data = b'{"note": "caf\xe9", "password": "' + _VALUE.encode() + b'"}\n'
    after, _ = _scan(tmp_path, name, data)
    assert after is not None
    assert _VALUE.encode() not in after
    assert b"caf\xe9" in after


def test_a_value_with_a_bad_byte_is_masked_whole(tmp_path: Path) -> None:
    after, proof = _scan(tmp_path, "outputs/stdout.txt", b"DB_PASSWORD=p\xe4ss" + _LINE[12:])
    assert after == _MASKED
    (finding,) = proof["findings"]  # type: ignore[misc]
    assert finding["byte_length"] == len(b"p\xe4ss") + len(_VALUE)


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
