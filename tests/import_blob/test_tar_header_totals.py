"""What ``tarfile`` reads before it yields a member is bounded in total, not only per header.

The per-member budget sees a member once ``tarfile`` has parsed it. Sparse maps are read
before that, and every extended header stays in memory with its member, so both need a
bound of their own.
"""

from __future__ import annotations

import gzip
import io
import tarfile
from pathlib import Path

import pytest

from novafabric import _bounded_tar
from novafabric.export_blob.packing import member_statement
from novafabric.import_blob.service import EXIT_INVALID, import_batch
from novafabric.import_blob.unpack import UnpackError, safe_extract_tar

END = b"\0" * (2 * tarfile.BLOCKSIZE)


def _entry(name: str, pax: dict[str, str] | None = None, kind: bytes = tarfile.REGTYPE) -> bytes:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.pax_headers = pax or {}
    return info.tobuf(format=tarfile.PAX_FORMAT if pax else tarfile.GNU_FORMAT)


_SPARSE_1_0 = {"GNU.sparse.major": "1", "GNU.sparse.minor": "0"}
SPARSE = {
    "1.0": _entry("x", _SPARSE_1_0) + b"1\n0\n0\n".ljust(tarfile.BLOCKSIZE, b"\0"),
    "1.0 with a map that is no number": _entry("x", _SPARSE_1_0)
    + b"zz\n".ljust(tarfile.BLOCKSIZE, b"\0"),
    "0.1": _entry("x", {"GNU.sparse.map": "0,0"}),
    "0.0": _entry("x", {"GNU.sparse.size": "0"}),
    "old GNU": _entry("x", kind=tarfile.GNUTYPE_SPARSE),
}


@pytest.mark.parametrize("name", [
    "_proc_member", "_proc_gnusparse_00", "_proc_gnusparse_01", "_proc_gnusparse_10",
])
def test_tarfile_still_has_the_hooks_the_bounds_rely_on(name: str) -> None:
    assert callable(getattr(tarfile.TarInfo, name, None))


@pytest.mark.parametrize("form", sorted(SPARSE))
def test_a_sparse_entry_is_refused_before_its_map_is_read(form: str, tmp_path: Path) -> None:
    with pytest.raises(UnpackError, match="pack it again without sparse entries"):
        safe_extract_tar(SPARSE[form] + END, tmp_path / "out")


def test_extended_headers_are_bounded_in_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_bounded_tar, "MAX_TOTAL_EXTENDED_HEADER_BYTES", 10_000)
    raw = b"".join(_entry(f"f{i}", {"comment": "c" * 900}) for i in range(20)) + END
    with pytest.raises(UnpackError, match="extended tar headers"):
        safe_extract_tar(raw, tmp_path / "out")


def test_the_total_starts_again_for_each_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_bounded_tar, "MAX_TOTAL_EXTENDED_HEADER_BYTES", 10_000)
    raw = b"".join(_entry(f"f{i}", {"comment": "c" * 900}) for i in range(6)) + END
    for turn in range(3):
        assert safe_extract_tar(raw, tmp_path / str(turn)) == 6


def test_global_headers_have_a_smaller_total(tmp_path: Path) -> None:
    # Every later member carries a copy of them all.
    one = tarfile.TarInfo.create_pax_global_header({"a": "c" * 600_000})
    two = tarfile.TarInfo.create_pax_global_header({"b": "c" * 600_000})
    assert safe_extract_tar(one + _entry("x") + END, tmp_path / "one") == 1
    with pytest.raises(UnpackError, match="global"):
        safe_extract_tar(one + two + _entry("x") + END, tmp_path / "two")


def test_the_statement_of_a_member_is_read_under_the_same_bounds() -> None:
    stated = tarfile.TarInfo.create_pax_global_header({"NOVAFABRIC.x": "1"})
    assert member_statement(stated + _entry("x") + END) == {"NOVAFABRIC.x": "1"}
    with pytest.raises(tarfile.TarError, match="sparse"):
        member_statement(stated + SPARSE["1.0"] + END)


def test_a_courier_archive_with_a_sparse_entry_is_invalid_with_a_receipt(
    tmp_path: Path, store_root: Path, public_pem: bytes, receipts_dir: Path,
    audit_path: Path, registry_db: Path,
) -> None:
    archive = tmp_path / "courier.tar.gz"
    archive.write_bytes(gzip.compress(SPARSE["1.0 with a map that is no number"] + END))
    outcome = import_batch(
        archive, capsule_root=store_root, public_key_pem=public_pem,
        receipts_dir=receipts_dir, audit_log_path=audit_path, db_path=registry_db,
    )
    assert outcome.exit_code == EXIT_INVALID
    assert outcome.receipt_path is not None and outcome.receipt_path.is_file()
    assert not store_root.exists() or not any(store_root.iterdir())


def test_ordinary_entries_and_long_names_still_extract(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for i in range(50):
            info = tarfile.TarInfo(f"{'d' * 150}/{i}.txt")
            info.size = 2
            tf.addfile(info, io.BytesIO(b"ok"))
    assert safe_extract_tar(buf.getvalue(), tmp_path / "out") == 50
