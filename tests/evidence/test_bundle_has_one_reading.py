"""An Evidence Bundle has one reading: every byte belongs to a listed member or the index.

ZIP lets an archive carry bytes a given reader skips, and states most member facts twice
(the header in front of the data and the central directory). The verifier accepts neither
unaccounted bytes nor two statements that differ.
"""

from __future__ import annotations

import io
import json
import random
import stat
import struct
import zipfile
from pathlib import Path
from typing import IO

import pytest
import yaml
from _bundle_layout import (
    _ADDED,
    _DISAGREE,
    _END_FIELDS,
    _LOCAL_FIELDS,
    _NOT_A_FILE,
    _OUTSIDE,
    _directory,
    _insert,
    _marked_as,
    _second_member,
    _zip64,
)
from typer.testing import CliRunner

from novafabric.cli.export_evidence import _rewrite_zip_entry
from novafabric.cli.main import app
from novafabric.evidence import zip_layout
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.bundle_verify import verify_bundle_archive
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.evidence.zip_layout import layout_problems


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build(tmp_path_factory.mktemp("one-reading"))


def _build(root: Path, outputs: dict[str, bytes] | None = None) -> Path:
    capsule = root / "run-one"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_text("hello\n" * 20)
    (capsule / "env.lock").write_text("python=3.13\n")
    for name, body in (outputs or {}).items():
        (capsule / "outputs" / name).write_bytes(body)
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "run-one", "status": "success", "command": ["true"]})
    )
    (capsule / "redaction-proof.json").write_text(json.dumps({
        "findings": [], "unsafe_skips": [], "proof_id": "p1", "chain_hash": "sha256:" + "a" * 64,
        "findings_count": {"total": 0}, "scanner": {"name": "test"},
    }))
    for name in ("trace.jsonl", "model-calls.jsonl", "tool-calls.jsonl", "assets.jsonl"):
        (capsule / name).write_text("")
    mp = pytest.MonkeyPatch()
    mp.setenv("NOVAFABRIC_HOME", str(root / "home"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        mp.delenv(name, raising=False)
    try:
        private, _ = generate_keypair(root / "keys")
        return EvidenceBundleBuilder(capsule, LocalSigner(private), root / "b.zip").build()
    finally:
        mp.undo()


def _problems(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        outcome = verify_bundle_archive(zf)
    assert outcome.ok is not bool(outcome.container_problems) or outcome.problems()
    return outcome.container_problems


@pytest.mark.parametrize("name", list(_ADDED))
def test_added_bytes_are_refused(bundle: Path, name: str) -> None:
    change, reason = _ADDED[name]

    problems = _problems(change(bundle.read_bytes()))

    assert [p for p in problems if p.startswith(reason)], problems


@pytest.mark.parametrize("field", list(_LOCAL_FIELDS))
def test_a_member_header_that_differs_from_the_directory_is_refused(
    bundle: Path, field: str
) -> None:
    data = bytearray(bundle.read_bytes())
    data[_second_member(bytes(data)) + _LOCAL_FIELDS[field]] ^= 0x01

    problems = _problems(bytes(data))

    assert [p for p in problems if p.startswith(_DISAGREE)], problems


@pytest.mark.parametrize("kind", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFDIR, stat.S_IFCHR])
def test_a_member_marked_as_not_a_regular_file_is_refused(bundle: Path, kind: int) -> None:
    """Extraction tools follow the mark: ``unzip`` makes a link where the verifier read a file."""
    problems = _problems(_marked_as(bundle.read_bytes(), kind))

    assert [p for p in problems if p.startswith(_NOT_A_FILE)], problems


# offset in an index entry of a field no header repeats, and another value for it
_INDEX_ONLY_FIELDS = {
    "made-by-version": (4, 63),
    "made-by-system": (5, 0),
    "disk-number-start": (34, 1),
    "text-flag": (36, 1),
    "dos-attributes": (38, 0x01),
    "permissions": (40, 0xFF),
}


@pytest.mark.parametrize("field", list(_INDEX_ONLY_FIELDS))
def test_an_index_only_field_that_changes_no_name_or_content_is_accepted(
    bundle: Path, field: str
) -> None:
    """Pins the list in ``docs/browser-verifier/README.md``."""
    offset, value = _INDEX_ONLY_FIELDS[field]
    data = bytearray(bundle.read_bytes())
    data[_directory(bytes(data)) + offset] = value

    with zipfile.ZipFile(io.BytesIO(bytes(data))) as zf:
        outcome = verify_bundle_archive(zf)

    assert data != bundle.read_bytes() and outcome.ok, outcome.problems()


def test_bytes_hidden_inside_a_compressed_stream_are_refused(bundle: Path) -> None:
    data = bundle.read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        member = next(i for i in zf.infolist() if i.compress_type == zipfile.ZIP_DEFLATED)
    start = member.header_offset
    lengths = struct.unpack("<HH", data[start + 26 : start + 30])
    after = start + 30 + sum(lengths) + member.compress_size
    grown = bytearray(_insert(data, after, b"other"))
    size = struct.pack("<I", member.compress_size + 5)
    grown[start + 18 : start + 22] = size
    p = _directory(bytes(grown))
    while struct.unpack("<I", grown[p + 42 : p + 46])[0] != start:
        p += 46 + sum(struct.unpack("<HHH", grown[p + 28 : p + 34]))
    grown[p + 20 : p + 24] = size

    problems = _problems(bytes(grown))

    assert [p for p in problems if p.startswith(_OUTSIDE)], problems


def _rewritten(data: bytes, *, stream: bool) -> bytes:
    """The same members written again, as another tool would."""

    class _Unseekable(io.BytesIO):
        def seek(self, *args: int) -> int:
            raise OSError("unseekable")

        def tell(self) -> int:
            raise OSError("unseekable")

    out = _Unseekable() if stream else io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            if not stream:
                info.extra = struct.pack("<HH4s", 0x5455, 4, b"time")
            dst.writestr(info, src.read(info), compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


@pytest.mark.parametrize("stream", [True, False], ids=["data-descriptors", "extra-fields"])
def test_a_bundle_rewritten_by_another_tool_is_told_to_export_again(
    bundle: Path, stream: bool
) -> None:
    problems = _problems(_rewritten(bundle.read_bytes(), stream=stream))

    assert problems and all("export it again" in p for p in problems), problems


def test_a_bundle_as_built_has_one_reading(bundle: Path) -> None:
    """Regression pin: passes without the check; fails if the check refuses a built bundle."""
    with zipfile.ZipFile(bundle) as zf:
        outcome = verify_bundle_archive(zf)

    assert outcome.container_problems == [] and outcome.ok, outcome.problems()


def test_nova_verify_names_the_reason_and_fails(bundle: Path, tmp_path: Path) -> None:
    changed = tmp_path / "changed.zip"
    changed.write_bytes(bundle.read_bytes() + b"other")

    result = CliRunner().invoke(app, ["verify", str(changed)], env={"COLUMNS": "200"})

    assert result.exit_code != 0, result.output
    assert _OUTSIDE in result.output


@pytest.mark.parametrize("saturate", [True, False], ids=["deferring", "repeating"])
def test_a_bundle_closed_by_zip64_records_has_one_reading(bundle: Path, saturate: bool) -> None:
    assert _problems(_zip64(bundle.read_bytes(), saturate=saturate)) == []


def test_a_bundle_our_exporter_writes_with_zip64_records_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 1)  # as an archive too big for ZIP32
    data = _build(tmp_path).read_bytes()
    assert b"PK\x06\x07" in data

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        outcome = verify_bundle_archive(zf)

    assert outcome.container_problems == [] and outcome.ok, outcome.problems()


@pytest.mark.parametrize("saturate", [True, False], ids=["deferring", "repeating"])
@pytest.mark.parametrize("field", list(_END_FIELDS))
def test_an_end_record_field_that_differs_from_the_zip64_record_is_refused(
    bundle: Path, field: str, saturate: bool
) -> None:
    problems = _problems(_zip64(bundle.read_bytes(), saturate=saturate, wrong=field))

    assert [p for p in problems if p.startswith(_DISAGREE)], problems


def test_a_wrong_zip64_locator_offset_is_refused_by_the_layout_check(bundle: Path) -> None:
    """Some readers refuse to open such an archive; the check does not rely on that."""
    data = _zip64(bundle.read_bytes())
    stream = io.BytesIO(data)
    with zipfile.ZipFile(stream) as zf:
        stream.getbuffer()[len(data) - 22 - 12] ^= 0x01  # the locator's offset, after opening

        problems = layout_problems(zf)

    assert [p for p in problems if p.startswith(_OUTSIDE)], problems


@pytest.mark.parametrize("shift", [-1, 1])
def test_a_wrong_zip64_locator_offset_is_never_verified(bundle: Path, shift: int) -> None:
    data = bytearray(_zip64(bundle.read_bytes()))
    at = len(data) - 22 - 12
    data[at : at + 8] = struct.pack("<Q", struct.unpack("<Q", data[at : at + 8])[0] + shift)

    try:
        problems = _problems(bytes(data))
    except zipfile.BadZipFile:
        return  # the standard library would not open it

    assert [p for p in problems if p.startswith(_OUTSIDE)], problems


# Past zipfile.ZIP64_LIMIT the standard library writes ZIP64 extra fields. The limit is
# lowered here so that small files cross it.
def _blobs(size: int, *names: str) -> dict[str, bytes]:
    return {name: random.Random(name).randbytes(size) for name in names}


# "members-past-the-limit" needs every member well below the limit and all of them together
# above it. The bundle's own schemas are members too, and grow.
# name -> (limit, incompressible outputs, has ZIP64 in a header, has ZIP64 in the directory)
_PAST_THE_LIMIT = {
    "large-members": (20_000, _blobs(40_000, "a.bin", "b.bin"), True, True),
    "size-near-the-limit": (4_190_000, _blobs(4_000_000, "a.bin"), True, False),
    "members-past-the-limit": (200_000, _blobs(80_000, "a.bin", "b.bin", "c.bin"), False, True),
}


@pytest.mark.parametrize("case", list(_PAST_THE_LIMIT))
def test_a_bundle_our_exporter_writes_past_the_zip64_limit_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    limit, blobs, in_header, in_directory = _PAST_THE_LIMIT[case]
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", limit)
    built = _build(tmp_path, blobs)

    with zipfile.ZipFile(built) as zf:
        outcome = verify_bundle_archive(zf)
        readme = zf.read("README.md")
        data = built.read_bytes()
        assert any(data[i.header_offset + 28] for i in zf.infolist()) is in_header
        assert any(i.extra for i in zf.infolist()) is in_directory
    assert outcome.container_problems == [] and outcome.ok, outcome.problems()

    _rewrite_zip_entry(built, "README.md", readme)  # as `export-evidence` does to timestamp

    assert _problems(built.read_bytes()) == []


def _archive(extra: bytes = b"") -> bytes:
    """An archive as our builders write one; call with the limit lowered to 1000."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, size in (("large", 3000), ("near", 980), ("far", 10)):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 2, 3, 4, 6))
            info.compress_type, info.extra = zipfile.ZIP_DEFLATED, extra
            zf.writestr(info, random.Random(name).randbytes(size))
    return buffer.getvalue()


def _layout(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return layout_problems(zf)


def _header(data: bytes, name: str) -> int:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return zf.getinfo(name).header_offset


def _record(data: bytes, name: str) -> int:
    """Offset of the directory record of *name*."""
    return data.rindex(name.encode()) - 46


def _added(data: bytes, at: int, delta: int) -> bytes:
    return data[:at] + bytes([(data[at] + delta) % 256]) + data[at + 1 :]


def _put(data: bytes, at: int, value: bytes) -> bytes:
    return data[:at] + value + data[at + len(value) :]


# name -> one changed byte or field in the ZIP64 statements of `_archive()`
_TAMPERED = {
    "header-size-value": lambda d: _added(d, _header(d, "large") + 30 + 5 + 4, 1),
    "header-compressed-value": lambda d: _added(d, _header(d, "large") + 30 + 5 + 12, 1),
    "header-field-id": lambda d: _added(d, _header(d, "large") + 30 + 5, 1),
    "header-field-length": lambda d: _added(d, _header(d, "large") + 30 + 5 + 2, -8),
    "header-size-not-deferred": lambda d: _put(
        d, _header(d, "large") + 22, struct.pack("<I", 3000)
    ),
    "header-version": lambda d: _put(d, _header(d, "far") + 4, struct.pack("<H", 45)),
    "directory-field-id": lambda d: _added(d, _record(d, "large") + 46 + 5, 1),
    "directory-size-not-deferred": lambda d: _put(
        d, _record(d, "large") + 24, struct.pack("<I", 3000)
    ),
    "directory-offset-not-deferred": lambda d: _put(
        d, _record(d, "far") + 42, struct.pack("<I", _header(d, "far"))
    ),
    "directory-version": lambda d: _put(d, _record(d, "far") + 6, struct.pack("<H", 20)),
}


def test_the_zip64_fields_of_the_standard_library_are_one_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 1000)

    assert _layout(_archive()) == []


@pytest.mark.parametrize("name", list(_TAMPERED))
def test_a_changed_zip64_statement_is_refused(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 1000)
    data = _archive()
    changed = _TAMPERED[name](data)
    assert changed != data

    try:
        problems = _layout(changed)
    except zipfile.BadZipFile:
        return  # the standard library would not open it

    assert problems


@pytest.mark.parametrize(
    "extra",
    [struct.pack("<HH", 0xCAFE, 0), struct.pack("<HHQ", 1, 8, 7)],
    ids=["another-field", "second-zip64-field"],
)
def test_a_field_besides_the_zip64_one_is_refused(
    monkeypatch: pytest.MonkeyPatch, extra: bytes
) -> None:
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 1000)

    problems = _layout(_archive(extra))

    assert [p for p in problems if p.startswith(_OUTSIDE)], problems


def test_zip64_fields_that_no_value_needs_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as lowered:
        lowered.setattr(zipfile, "ZIP64_LIMIT", 1000)
        data = _archive()

    problems = _layout(data)

    assert [p for p in problems if p.startswith(_OUTSIDE)], problems


def test_the_scan_stops_at_the_first_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Directory entries that share bytes must not each be inflated."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a", b"x" * 1024)
        zf.filelist.extend([zf.filelist[0]] * 50)
    inflated: list[str] = []
    check = zip_layout._check_stream

    def counted(handle: IO[bytes], info: zipfile.ZipInfo, found: list[str]) -> None:
        inflated.append(info.filename)
        check(handle, info, found)

    monkeypatch.setattr(zip_layout, "_check_stream", counted)
    with zipfile.ZipFile(data) as zf:
        assert zip_layout.layout_problems(zf) == [zip_layout.OUTSIDE]
    assert inflated == ["a"]


def _layout_of(*names: str) -> list[str]:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in names:
            zf.writestr(name, b"x")
    with zipfile.ZipFile(buffer) as zf:
        return layout_problems(zf)


@pytest.mark.parametrize("name", [
    "./run-capsule/capsule.yaml", "run-capsule/./capsule.yaml", "run-capsule//capsule.yaml",
    "x/../run-capsule/capsule.yaml", "../capsule.yaml", "/run-capsule/capsule.yaml", "a/..",
])
def test_a_member_name_that_is_not_a_plain_relative_path_is_refused(name: str) -> None:
    assert _layout_of("run-capsule/capsule.yaml", name) == [zip_layout.NAME]


def test_dots_inside_a_name_part_are_plain() -> None:
    assert _layout_of("a/...", "a/..b", "a/.hidden", "a/b..") == []


@pytest.mark.parametrize(("first", "second"), [
    ("run-capsule/outputs/a.txt", "run-capsule/outputs/A.txt"),
    ("run-capsule/outputs/a.txt", "run-capsule\\outputs\\a.txt"),
    ("run-capsule/outputs/\u00e9.txt", "run-capsule/outputs/e\u0301.txt"),
    ("run-capsule/outputs/stra\u00dfe", "run-capsule/outputs/STRASSE"),
    ("run-capsule/outputs/a.txt", "run-capsule/outputs/a.txt. "),
])
def test_names_that_can_land_on_one_file_are_warned_about(first: str, second: str) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(first, b"x")
        zf.writestr(second, b"y")
    with zipfile.ZipFile(buffer) as zf:
        [warning] = zip_layout.name_warnings(zf)
        assert zip_layout.layout_problems(zf) == []
    assert warning.startswith(zip_layout.SAME_FILE)


def test_many_colliding_names_are_counted_not_listed() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for letter in "abcdefgh":
            zf.writestr(f"d/{letter}", b"x")
            zf.writestr(f"d/{letter.upper()}", b"y")
    with zipfile.ZipFile(buffer) as zf:
        warnings = zip_layout.name_warnings(zf)
    assert len(warnings) == 6
    assert warnings[-1].endswith("3 more pair(s)")


def test_a_bundle_with_colliding_names_still_verifies(tmp_path: Path) -> None:
    built = _build(tmp_path, {"Notes.txt": b"one\n", "notes.txt": b"two\n"})

    with zipfile.ZipFile(built) as zf:
        outcome = verify_bundle_archive(zf)

    assert outcome.ok, outcome.problems()
    assert len(outcome.name_warnings) == 1
    result = CliRunner().invoke(app, ["verify", str(built)])
    assert result.exit_code == 0, result.output
    assert zip_layout.SAME_FILE in result.output
    report = CliRunner().invoke(app, ["verify", "--json", str(built)])
    assert json.loads(report.output)["name_warnings"] == outcome.name_warnings


@pytest.mark.parametrize(
    "name", ["..\\..\\evil", "run-capsule\\x\\..\\capsule.yaml", "\\evil"]
)
def test_a_name_that_leads_out_of_the_folder_on_windows_is_warned_about(name: str) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(name, b"x")
    with zipfile.ZipFile(buffer) as zf:
        [warning] = zip_layout.name_warnings(zf)
        assert zip_layout.layout_problems(zf) == []
    assert warning.startswith(zip_layout.OUTSIDE_ON_WINDOWS)
