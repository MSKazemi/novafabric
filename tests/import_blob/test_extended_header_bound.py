"""Extended tar headers are bounded before ``tarfile`` reads them into memory.

The import budget (entries, uncompressed bytes, ratio) is checked per member,
from the header ``tarfile`` yields. A pax or GNU long-name header is not a
member: ``tarfile`` reads its whole body into memory first, then yields the
member it describes. One such header that expands to 2 GiB, compressed to a few
MB, made ``nova import`` allocate 2 GiB before any check ran. And ``tarfile``
parses each pax header's successor recursively, so a few hundred chained
headers raised ``RecursionError``, a traceback that skipped the import receipt.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest

from novafabric.import_blob import unpack
from novafabric.import_blob.service import import_batch
from novafabric.import_blob.unpack import UnpackError, safe_extract_tar


def _tar(entries: list[tarfile.TarInfo], payloads: list[bytes], *, fmt: int, gz: bool) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz" if gz else "w", format=fmt) as tf:
        for info, data in zip(entries, payloads, strict=True):
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _file(name: str, *, pax: dict[str, str] | None = None) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name=name)
    if pax:
        info.pax_headers = pax
    return info


def _chained_pax_headers(count: int) -> bytes:
    """*count* pax headers in a row, then one regular member, as raw tar bytes."""
    one = _file("x", pax={"comment": "c"})
    # tobuf() is the pax header block + its body + the member's ustar block;
    # dropping the last 512 bytes leaves one pax header alone.
    pax_only = one.tobuf(format=tarfile.PAX_FORMAT)[: -tarfile.BLOCKSIZE]
    member = _file("outputs.txt")
    member.size = 2
    body = member.tobuf(format=tarfile.PAX_FORMAT) + b"ok".ljust(tarfile.BLOCKSIZE, b"\0")
    return pax_only * count + body + b"\0" * (2 * tarfile.BLOCKSIZE)


def test_tarfile_still_has_the_hook_the_bound_relies_on() -> None:
    # _BoundedTarInfo overrides this private dispatch method; if a Python
    # release renames it, the bound silently stops applying.
    assert callable(getattr(tarfile.TarInfo, "_proc_member", None))


def test_an_oversized_pax_header_is_refused(tmp_path: Path) -> None:
    big = "c" * (unpack.MAX_EXTENDED_HEADER_BYTES + 1024)
    data = _tar(
        [_file("capsule.yaml", pax={"comment": big})],
        [b"run_id: x\n"],
        fmt=tarfile.PAX_FORMAT,
        gz=True,
    )
    assert len(data) < 64 * 1024  # small on the wire
    with pytest.raises(UnpackError, match="extended tar header"):
        safe_extract_tar(data, tmp_path / "out")
    assert not (tmp_path / "out" / "capsule.yaml").exists()


def test_an_oversized_gnu_long_name_is_refused(tmp_path: Path) -> None:
    name = "a" * (unpack.MAX_EXTENDED_HEADER_BYTES + 1024)
    data = _tar([_file(name)], [b"d"], fmt=tarfile.GNU_FORMAT, gz=True)
    with pytest.raises(UnpackError, match="extended tar header"):
        safe_extract_tar(data, tmp_path / "out")


def test_chained_pax_headers_are_a_refusal_not_a_recursion_error(tmp_path: Path) -> None:
    data = _chained_pax_headers(3000)
    with pytest.raises(UnpackError):
        safe_extract_tar(data, tmp_path / "out")


def test_ordinary_pax_and_gnu_long_names_still_extract(tmp_path: Path) -> None:
    long_dir = "d" * 150
    pax = _tar(
        [_file(f"{long_dir}/x.txt", pax={"comment": "honest"})],
        [b"pax"],
        fmt=tarfile.PAX_FORMAT,
        gz=False,
    )
    assert safe_extract_tar(pax, tmp_path / "pax") == 1
    assert (tmp_path / "pax" / long_dir / "x.txt").read_bytes() == b"pax"

    gnu = _tar([_file(f"{long_dir}/y.txt")], [b"gnu"], fmt=tarfile.GNU_FORMAT, gz=False)
    assert safe_extract_tar(gnu, tmp_path / "gnu") == 1
    assert (tmp_path / "gnu" / long_dir / "y.txt").read_bytes() == b"gnu"


def test_a_courier_archive_with_an_oversized_header_is_invalid_with_a_receipt(
    tmp_path: Path,
    store_root: Path,
    public_pem: bytes,
    receipts_dir: Path,
    audit_path: Path,
    registry_db: Path,
) -> None:
    big = "c" * (unpack.MAX_EXTENDED_HEADER_BYTES + 1024)
    archive = tmp_path / "courier.tar.gz"
    archive.write_bytes(
        _tar(
            [_file("export-manifest.json", pax={"comment": big})],
            [b"{}"],
            fmt=tarfile.PAX_FORMAT,
            gz=True,
        )
    )
    outcome = import_batch(
        archive,
        capsule_root=store_root,
        public_key_pem=public_pem,
        receipts_dir=receipts_dir,
        audit_log_path=audit_path,
        db_path=registry_db,
    )
    assert outcome.exit_code == 3
    assert outcome.receipt.verification.status == "INVALID"
    assert "extended tar header" in outcome.receipt.verification.problems[0]
    assert outcome.receipt_path is not None and outcome.receipt_path.is_file()
