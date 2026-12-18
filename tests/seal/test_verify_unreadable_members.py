"""``nova verify`` refuses a bundle it cannot read, with a message and never a traceback.

An encrypted entry raises ``RuntimeError`` and a corrupt bzip2 stream ``OSError``; the
shared verifier caught neither, so one such member ended the command in a traceback.
The server's copy of the error list already held both.
"""

from __future__ import annotations

import io
import json
import struct
import zipfile
from pathlib import Path

import pytest
from click.testing import Result
from tests.seal.test_verify_evidence_bundle import _files, _make_bundle
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.bundle import _canonical_manifest_hash

runner = CliRunner()

MEMBERS = ["README.md", "manifest.json", "attestations/run.intoto.json", "signatures/run.cert"]

#: (general purpose flags, compression method) written over an intact member.
UNREADABLE: dict[str, tuple[int | None, int | None]] = {
    "encrypted": (1, None),
    "unknown-method": (None, 99),
    "not-bzip2": (None, zipfile.ZIP_BZIP2),
    "not-lzma": (None, zipfile.ZIP_LZMA),
    # Zstandard: an unknown method before Python 3.14, a ``ZstdError`` from 3.14.
    "not-zstd": (None, 93),
}


def _central_offset(raw: bytes, member: str) -> int:
    at = raw.find(b"PK\x01\x02")
    while raw[at + 46 : at + 46 + len(member)] != member.encode():
        at = raw.find(b"PK\x01\x02", at + 4)
    return at


def _patched(raw: bytes, member: str, flags: int | None, method: int | None) -> bytes:
    """*raw* with *member*'s flags or method changed in both of its headers."""
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        local = zf.getinfo(member).header_offset
    central = _central_offset(raw, member)
    out = bytearray(raw)
    for flags_at, method_at in ((local + 6, local + 8), (central + 8, central + 10)):
        if flags is not None:
            struct.pack_into("<H", out, flags_at, flags)
        if method is not None:
            struct.pack_into("<H", out, method_at, method)
    return bytes(out)


def _intact(tmp_path: Path, extra: dict[str, bytes] | None = None) -> bytes:
    return _make_bundle(tmp_path / "ev.zip", {**_files(), **(extra or {})}).read_bytes()


def _verify(tmp_path: Path, raw: bytes, *options: str) -> Result:
    bad = tmp_path / "bad.zip"
    bad.write_bytes(raw)
    return runner.invoke(app, ["verify", *options, str(bad)])


def _assert_refused(result: Result) -> None:
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == 1, result.output
    assert "PASSED" not in result.output


@pytest.mark.parametrize("damage", UNREADABLE)
@pytest.mark.parametrize("member", MEMBERS)
def test_an_unreadable_member_is_named_and_refused(
    tmp_path: Path, member: str, damage: str
) -> None:
    flags, method = UNREADABLE[damage]

    result = _verify(tmp_path, _patched(_intact(tmp_path), member, flags, method))

    _assert_refused(result)
    if member == "manifest.json":
        assert "manifest.json is damaged" in result.output
    else:
        assert "Evidence Bundle verification FAILED" in result.output
        assert f"modified: {member}" in result.output


def test_a_manifest_cannot_declare_an_unreadable_member_as_its_digest(tmp_path: Path) -> None:
    """The verifier's "could not read it" answer must never equal a recorded digest."""
    with zipfile.ZipFile(io.BytesIO(_intact(tmp_path))) as zf:
        members = {name: zf.read(name) for name in zf.namelist()}
    manifest = json.loads(members["manifest.json"])
    del manifest["manifest_hash"]
    for artifact in manifest["artifacts"]:
        if artifact["path"] == "README.md":
            artifact["sha256"] = "unreadable:RuntimeError"
    manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
    members["manifest.json"] = json.dumps(manifest).encode()
    crafted = io.BytesIO()
    with zipfile.ZipFile(crafted, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)

    result = _verify(tmp_path, _patched(crafted.getvalue(), "README.md", 1, None))

    _assert_refused(result)
    assert "Evidence Bundle verification FAILED" in result.output
    assert "modified: README.md" in result.output


@pytest.mark.parametrize("member", ["manifest.dsse.tsr", "attestations/run.intoto.json"])
def test_an_unreadable_timestamp_input_is_refused(tmp_path: Path, member: str) -> None:
    anchors = tmp_path / "tsa-ca.pem"
    anchors.write_text("not read before the token is\n")
    raw = _intact(tmp_path, {"manifest.dsse.tsr": b"\x30\x03\x02\x01\x00"})

    result = _verify(
        tmp_path, _patched(raw, member, 1, None), "--tsa-ca-bundle", str(anchors)
    )

    _assert_refused(result)
    assert "timestamp input is unreadable" in result.output
    assert "Evidence Bundle verification FAILED" in result.output


def test_an_archive_from_a_newer_zip_version_is_refused(tmp_path: Path) -> None:
    raw = _intact(tmp_path)
    out = bytearray(raw)
    struct.pack_into("<H", out, _central_offset(raw, "README.md") + 6, 100)

    result = _verify(tmp_path, bytes(out))

    _assert_refused(result)
    assert "not a readable ZIP" in result.output


def test_a_member_name_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    raw = _intact(tmp_path)
    at = _central_offset(raw, "README.md")
    out = bytearray(raw)
    struct.pack_into("<H", out, at + 8, 0x800)
    out[at + 46] = 0xFF

    result = _verify(tmp_path, bytes(out))

    _assert_refused(result)
    assert "not a readable ZIP" in result.output
