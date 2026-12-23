"""``nova verify`` refuses a bundle it cannot read, with a message and never a traceback.

An encrypted entry raises ``RuntimeError`` and a corrupt bzip2 stream ``OSError``; the
shared verifier caught neither, so one such member ended the command in a traceback.
The server's copy of the error list already held both.
"""

from __future__ import annotations

import io
import json
import struct
import tracemalloc
import zipfile
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from click.testing import Result
from evidence.test_bundle_has_one_reading import _build
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.cli.verify import _bundle_tsa_check
from novafabric.evidence.bundle import _canonical_manifest_hash
from seal.test_verify_evidence_bundle import _files, _make_bundle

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


def _newer_version(raw: bytes, member: str) -> bytes:
    """*member* asks for a ZIP version newer than ``zipfile`` reads."""
    out = bytearray(raw)
    struct.pack_into("<H", out, _central_offset(raw, member) + 6, 100)
    return bytes(out)


def _name_not_utf8_in_directory(raw: bytes, member: str) -> bytes:
    """*member*'s central directory entry claims UTF-8 and is not."""
    at = _central_offset(raw, member)
    out = bytearray(raw)
    struct.pack_into("<H", out, at + 8, 0x800)
    out[at + 46] = 0xFF
    return bytes(out)


def _name_not_utf8_in_local_header(raw: bytes, member: str) -> bytes:
    """The same, only in the local header: the archive opens, the member does not."""
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        local = zf.getinfo(member).header_offset
    out = bytearray(raw)
    struct.pack_into("<H", out, local + 6, 0x800)
    out[local + 30] = 0xFF
    return bytes(out)


#: Every way a member is made unreadable here, for the other bundle readers' tests.
DAMAGE: dict[str, Callable[[bytes, str], bytes]] = {
    **{
        name: partial(_patched, flags=flags, method=method)
        for name, (flags, method) in UNREADABLE.items()
    },
    "newer-version": _newer_version,
    "name-not-utf8": _name_not_utf8_in_directory,
    "local-name-not-utf8": _name_not_utf8_in_local_header,
}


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


@pytest.mark.parametrize("member", MEMBERS)
def test_a_name_that_is_not_utf8_only_in_the_local_header_is_refused(
    tmp_path: Path, member: str
) -> None:
    result = _verify(tmp_path, _name_not_utf8_in_local_header(_intact(tmp_path), member))

    _assert_refused(result)
    if member == "manifest.json":
        assert "manifest.json is damaged" in result.output
    else:
        assert f"modified: {member}" in result.output


def test_an_archive_from_a_newer_zip_version_is_refused(tmp_path: Path) -> None:
    result = _verify(tmp_path, _newer_version(_intact(tmp_path), "README.md"))

    _assert_refused(result)
    # ``zipfile`` raises before it attaches the entry's name, so none can be shown.
    assert "not a readable ZIP" in result.output
    assert "zip file version" in result.output


def test_a_member_name_that_is_not_utf8_is_named_and_refused(tmp_path: Path) -> None:
    result = _verify(tmp_path, _name_not_utf8_in_directory(_intact(tmp_path), "README.md"))

    _assert_refused(result)
    assert "not a readable ZIP" in result.output
    # The raw bytes, escaped: 0xFF where the "R" was.
    assert r"member name b'\xffEADME.md' is not valid UTF-8" in " ".join(result.output.split())


def _directory_offset_past_its_start(raw: bytes) -> bytes:
    """The end record places the index later than it is: every member offset goes negative."""
    end = raw.rfind(b"PK\x05\x06")
    out = bytearray(raw)
    struct.pack_into("<I", out, end + 16, struct.unpack_from("<I", raw, end + 16)[0] + 1000)
    return bytes(out)


def _zip64_header_offset(raw: bytes, value: int) -> bytes:
    """``README.md``'s header offset, deferred to a ZIP64 extra field holding *value*."""
    at = _central_offset(raw, "README.md")
    name_len, extra_len = struct.unpack_from("<HH", raw, at + 28)
    extra = struct.pack("<HHQ", 1, 8, value)
    out = bytearray(raw)
    struct.pack_into("<H", out, at + 30, extra_len + len(extra))
    struct.pack_into("<I", out, at + 42, 0xFFFFFFFF)
    out[at + 46 + name_len : at + 46 + name_len] = extra
    end = out.rfind(b"PK\x05\x06")
    struct.pack_into("<I", out, end + 12, struct.unpack_from("<I", out, end + 12)[0] + len(extra))
    return bytes(out)


@pytest.mark.parametrize(
    "damage",
    [
        _directory_offset_past_its_start,
        partial(_zip64_header_offset, value=2**62),
        partial(_zip64_header_offset, value=2**64 - 1),
    ],
    ids=["negative", "past-the-end", "past-any-file"],
)
def test_a_member_placed_outside_the_archive_is_named_and_refused(
    tmp_path: Path, damage: Callable[[bytes], bytes]
) -> None:
    result = _verify(tmp_path, damage(_intact(tmp_path)))

    _assert_refused(result)
    output = " ".join(result.output.split())
    # A shifted index misplaces every member; the first one is named.
    assert "places member '" in output and "outside the archive" in output


@pytest.mark.parametrize("name", ["a[/red]", "a[bold]"])
def test_a_member_name_that_looks_like_markup_is_printed_as_it_is(
    tmp_path: Path, name: str
) -> None:
    added = io.BytesIO(_intact(tmp_path))
    with zipfile.ZipFile(added, "a") as zf:
        zf.writestr(name, "x")

    result = _verify(tmp_path, added.getvalue())

    _assert_refused(result)
    assert f"not in manifest: {name}" in result.output


@pytest.mark.parametrize(
    "name, shown",
    [
        ("a\x1b[31mred", r"a\x1b[31mred"),
        ("a\rforged", r"a\rforged"),
        ("a\nforged line", r"a\nforged line"),
        ("a\u202egpj.txt", r"a\u202egpj.txt"),
    ],
    ids=["escape", "carriage-return", "newline", "bidi-override"],
)
def test_control_characters_in_a_member_name_are_printed_as_escapes(
    tmp_path: Path, name: str, shown: str
) -> None:
    added = io.BytesIO(_intact(tmp_path))
    with zipfile.ZipFile(added, "a") as zf:
        zf.writestr(name, "x")

    result = _verify(tmp_path, added.getvalue())

    _assert_refused(result)
    assert f"not in manifest: {shown}" in result.output
    # Nowhere in the report, the list of unsigned members included.
    assert name not in result.output
    assert not {"\x1b", "\r", "\u202e"} & set(result.output)


def _with_member(raw: bytes, name: str, body: bytes) -> bytes:
    """*raw* written again with *body* as the content of member *name*."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(out, "w") as dst:
        assert name in src.namelist()
        for info in src.infolist():
            dst.writestr(info.filename, body if info.filename == name else src.read(info))
    return out.getvalue()


def _nested(depth: int) -> str:
    return "[" * depth + "]" * depth


# 250 is over the bound; 60,000 parses on 3.14 and is too deep to print; 1,000,000 does not parse
@pytest.mark.parametrize("depth", [250, 60_000, 1_000_000])
@pytest.mark.parametrize(
    "manifest", ["%s", '{"run_id": %s}', '{"attestations": [%s]}'],
    ids=["whole", "run-id", "attestation"],
)
def test_a_deeply_nested_manifest_is_refused(
    tmp_path: Path, manifest: str, depth: int
) -> None:
    body = (manifest % _nested(depth)).encode()

    result = _verify(tmp_path, _with_member(_intact(tmp_path), "manifest.json", body))

    _assert_refused(result)
    assert "manifest.json is nested too deeply" in " ".join(result.output.split())


def test_a_manifest_nested_within_the_bound_is_still_judged(tmp_path: Path) -> None:
    body = ('{"extra": %s}' % _nested(150)).encode()

    result = _verify(tmp_path, _with_member(_intact(tmp_path), "manifest.json", body))

    _assert_refused(result)
    assert "Evidence Bundle verification FAILED" in result.output


def test_a_deeply_nested_redaction_proof_is_reported(tmp_path: Path) -> None:
    """Read for a signed redaction statement, whether or not its digest still matches."""
    raw = _build(tmp_path).read_bytes()

    result = _verify(
        tmp_path,
        _with_member(raw, "run-capsule/redaction-proof.json", _nested(1_000_000).encode()),
    )

    _assert_refused(result)
    assert "cannot read the signed content (ValueError: the JSON is nested too deeply" in " ".join(
        result.output.split()
    )


@pytest.mark.parametrize("bomb", ["manifest.dsse.tsr", "attestations/run.intoto.json"])
def test_the_timestamp_check_does_not_inflate_a_bzip2_member(tmp_path: Path, bomb: str) -> None:
    """``--tsa-ca-bundle`` reads two members itself, even after verification has failed."""
    archive = tmp_path / "bomb.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in ("manifest.dsse.tsr", "attestations/run.intoto.json"):
            if name == bomb:
                zf.writestr(name, b" " * (64 * 1024 * 1024), zipfile.ZIP_BZIP2)
            else:
                zf.writestr(name, b"small")

    tracemalloc.start()
    try:
        with zipfile.ZipFile(archive) as zf:
            ok, detail, _ = _bundle_tsa_check(
                zf, set(zf.namelist()), tmp_path / "ca.pem", crl_dir=None, crl_strict=False
            )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert (ok, detail) == (False, "timestamp input is unreadable: NotImplementedError")
    assert peak < 8 * 1024 * 1024, peak
