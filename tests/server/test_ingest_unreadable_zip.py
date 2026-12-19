"""An upload that ``zipfile`` cannot read is the client's error, not a server fault."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from novafabric.server.capsule_store import FilesystemCapsuleStore
from novafabric.server.config import IngestConfig
from novafabric.server.errors import BadRequestError
from novafabric.server.routes import capsules

MANIFEST = b"run_id: run-a\nschema_version: '0.1.0'\n"


def _zip(*, name: str = "capsule.yaml", compression: int = zipfile.ZIP_STORED) -> bytearray:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as zf:
        zf.writestr(name, MANIFEST * 20)
    return bytearray(buf.getvalue())


def _newer_zip_version() -> bytes:
    data = _zip()
    data[data.index(b"PK\x01\x02") + 6] = 99  # "version needed to extract" 9.9
    return bytes(data)


def _unknown_compression() -> bytes:
    data = _zip()
    data[8] = 99  # local header method
    data[data.index(b"PK\x01\x02") + 10] = 99  # central directory method
    return bytes(data)


def _name_that_is_not_utf8() -> bytes:
    data = _zip(name="é.txt")  # sets the UTF-8 name flag
    return bytes(data.replace("é".encode(), b"\xff\xfe"))


def _corrupt_deflate_stream() -> bytes:
    data = _zip(compression=zipfile.ZIP_DEFLATED)
    start = 30 + len("capsule.yaml")
    data[start : start + 4] = b"\xff\xff\xff\xff"
    return bytes(data)


def _bad_checksum() -> bytes:
    data = _zip()
    data[30 + len("capsule.yaml")] ^= 0xFF
    return bytes(data)


def _unpack(payload: bytes, tmp_path: Path) -> None:
    spool = tmp_path / "upload.zip"
    spool.write_bytes(payload)
    store = tmp_path / "capsules"
    store.mkdir()
    try:
        capsules._unpack_and_publish(spool, tmp_path, FilesystemCapsuleStore(store), IngestConfig())
    finally:
        assert not spool.exists()
        assert list(store.iterdir()) == []


@pytest.mark.parametrize(
    "build",
    [
        _newer_zip_version,
        _unknown_compression,
        _name_that_is_not_utf8,
        _corrupt_deflate_stream,
        _bad_checksum,
    ],
)
def test_an_unreadable_archive_is_a_bad_request(build, tmp_path: Path) -> None:
    with pytest.raises(BadRequestError):
        _unpack(build(), tmp_path)


def test_a_truncated_archive_is_a_bad_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def truncated(*args: object, **kwargs: object) -> None:
        raise EOFError

    monkeypatch.setattr(capsules.zipfile, "ZipFile", truncated)
    with pytest.raises(BadRequestError):
        _unpack(b"", tmp_path)
