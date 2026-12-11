"""Capsule upload: a corrupt, encrypted or clashing archive member is the client's error.

``POST /v0/capsules`` already answered 400 for a file that is not a ZIP at all,
but a ZIP whose central directory parses and whose *member* bytes are bad
escaped the ingest as an unhandled exception (a 500 with a traceback in the
server log): a CRC mismatch or bad local header (``zipfile.BadZipFile``),
corrupt deflate data (``zlib.error``), an unsupported compression method
(``NotImplementedError``), an encrypted member (``RuntimeError``). So did two
members that clash as file versus directory (``OSError``), and a name too long
for the filesystem. Two members that extract to one path were accepted, the
later silently replacing the earlier.

Now: unreadable member data → 400 naming the member; a path clash or an
overlong name → 422 ``zip_guard_violation`` / ``unsafe_member_name``; nothing
is published and no temporary is left behind.
"""

from __future__ import annotations

import io
import struct
import warnings
import zipfile
import zlib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import IngestConfig, ServerConfig  # noqa: E402
from novafabric.server.errors import BadRequestError  # noqa: E402
from novafabric.server.ingest import extract_archive, read_member_guarded  # noqa: E402

_LOCAL_SIG = b"PK\x03\x04"
_CENTRAL_SIG = b"PK\x01\x02"


def _manifest(run_id: str) -> bytes:
    return yaml.safe_dump(
        {
            "schema_version": "0.1.0",
            "novafabric_version": "0.6.12",
            "run_id": run_id,
            "created_at": "2026-04-15T10:00:00+00:00",
            "finished_at": "2026-04-15T10:00:01+00:00",
            "duration_ms": 1000,
            "command": ["python", "-c", "print('hi')"],
            "exit_code": 0,
            "status": "success",
        }
    ).encode()


def _zip(members: list[tuple[str, bytes]], *, stored: bool = True) -> bytes:
    """An in-memory ZIP with *members* in order; duplicate names are allowed."""
    buf = io.BytesIO()
    compression = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns on a duplicate name
        with zipfile.ZipFile(buf, "w", compression=compression) as zf:
            for name, data in members:
                zf.writestr(name, data)
    return buf.getvalue()


def _patch_central(data: bytes, index: int, offset: int, value: int) -> bytes:
    """Overwrite a 2-byte field of the *index*-th central directory record."""
    pos = -1
    for _ in range(index + 1):
        pos = data.index(_CENTRAL_SIG, pos + 1)
    at = pos + offset
    return data[:at] + struct.pack("<H", value) + data[at + 2 :]


def _set_encrypted(data: bytes, index: int) -> bytes:
    """Set general-purpose flag bit 0 (encrypted) on member *index*, both headers."""
    data = _patch_central(data, index, 8, 0x1)
    pos = -1
    for _ in range(index + 1):
        pos = data.index(_LOCAL_SIG, pos + 1)
    return data[: pos + 6] + struct.pack("<H", 0x1) + data[pos + 8 :]


def _deflated(payload: bytes) -> bytes:
    co = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
    return co.compress(payload) + co.flush()


def _corrupt_deflate_zip(run_id: str) -> bytes:
    """capsule.yaml intact; ``outputs/log.txt`` deflated, its stream replaced by junk."""
    payload = b"hello capsule " * 200
    data = _zip([("capsule.yaml", _manifest(run_id)), ("outputs/log.txt", payload)], stored=False)
    stream = _deflated(payload)
    assert data.count(stream) == 1
    # 0xFF: BFINAL=1 with the reserved block type 11 -> "invalid block type".
    return data.replace(stream, b"\xff" * len(stream))


def _bad_crc_zip(run_id: str) -> bytes:
    """A stored ``outputs/data.bin`` whose bytes no longer match its CRC-32."""
    data = _zip([("capsule.yaml", _manifest(run_id)), ("outputs/data.bin", b"A" * 64)])
    assert data.count(b"A" * 64) == 1
    return data.replace(b"A" * 64, b"B" * 64)


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    cdir = tmp_path / "runs"
    cdir.mkdir()
    return cdir


@pytest.fixture
def client(tmp_path: Path, capsule_dir: Path) -> TestClient:
    from novafabric.server import deps

    cfg = ServerConfig.model_validate(
        {"db_path": str(tmp_path / "test.db"), "insecure_no_auth": True}
    )
    app = create_app(cfg)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: capsule_dir
    return TestClient(app, raise_server_exceptions=False)


def _upload(client: TestClient, data: bytes) -> Any:
    return client.post(
        "/v0/capsules",
        files={"capsule": ("capsule.zip", io.BytesIO(data), "application/zip")},
    )


def _assert_nothing_published(capsule_dir: Path, run_id: str) -> None:
    assert not (capsule_dir / run_id).exists()
    spool = capsule_dir / ".ingest-tmp"
    leftovers = list(spool.iterdir()) if spool.exists() else []
    assert leftovers == [], f"ingest temporaries left behind: {leftovers}"


# --------------------------------------------------------------------------- #
# Unreadable member data -> 400 (was a 500)
# --------------------------------------------------------------------------- #


class TestUnreadableMemberIsA400:
    def test_crc_mismatch(self, client: TestClient, capsule_dir: Path) -> None:
        resp = _upload(client, _bad_crc_zip("crc-run"))
        assert resp.status_code == 400, resp.text
        err = resp.json()["error"]
        assert err["code"] == "bad_request"
        assert "outputs/data.bin" in err["message"]
        _assert_nothing_published(capsule_dir, "crc-run")

    def test_corrupt_deflate_stream(self, client: TestClient, capsule_dir: Path) -> None:
        resp = _upload(client, _corrupt_deflate_zip("deflate-run"))
        assert resp.status_code == 400, resp.text
        assert "outputs/log.txt" in resp.json()["error"]["message"]
        _assert_nothing_published(capsule_dir, "deflate-run")

    def test_encrypted_manifest(self, client: TestClient, capsule_dir: Path) -> None:
        data = _set_encrypted(_zip([("capsule.yaml", _manifest("enc-run"))]), 0)
        resp = _upload(client, data)
        assert resp.status_code == 400, resp.text
        message = resp.json()["error"]["message"]
        assert "capsule.yaml" in message
        assert "encrypted" in message
        _assert_nothing_published(capsule_dir, "enc-run")

    def test_unsupported_compression_method(
        self, client: TestClient, capsule_dir: Path
    ) -> None:
        data = _zip([("capsule.yaml", _manifest("aes-run")), ("outputs/x.bin", b"x")])
        data = _patch_central(data, 1, 10, 99)  # method 99 (AES): not readable here
        resp = _upload(client, data)
        assert resp.status_code == 400, resp.text
        assert "outputs/x.bin" in resp.json()["error"]["message"]
        _assert_nothing_published(capsule_dir, "aes-run")

    def test_intact_archive_still_uploads(self, client: TestClient, capsule_dir: Path) -> None:
        """Control: the same shapes, uncorrupted, publish as before (201)."""
        data = _zip(
            [("capsule.yaml", _manifest("ok-run")), ("outputs/log.txt", b"hello " * 50)],
            stored=False,
        )
        resp = _upload(client, data)
        assert resp.status_code == 201, resp.text
        assert (capsule_dir / "ok-run" / "outputs" / "log.txt").read_bytes() == b"hello " * 50


class TestUnreadableMemberHelpers:
    def test_read_member_guarded_raises_bad_request_on_bad_crc(self) -> None:
        data = _zip([("m.bin", b"A" * 64)])
        zf = zipfile.ZipFile(io.BytesIO(data.replace(b"A" * 64, b"B" * 64)))
        with pytest.raises(BadRequestError, match="m.bin"):
            read_member_guarded(zf, "m.bin", IngestConfig())

    def test_extract_archive_raises_bad_request_on_encrypted_member(
        self, tmp_path: Path
    ) -> None:
        data = _set_encrypted(_zip([("a.txt", b"plain"), ("b.txt", b"secret")]), 1)
        root = tmp_path / "x"
        root.mkdir()
        with pytest.raises(BadRequestError, match="encrypted"):
            extract_archive(zipfile.ZipFile(io.BytesIO(data)), root, IngestConfig())
        assert not (root / "b.txt").exists()

    def test_server_disk_error_is_not_reported_as_a_bad_archive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An OSError writing the extracted bytes (a full disk) stays the server's error."""
        data = _zip([("a.txt", b"x" * 10)])
        root = tmp_path / "x"
        root.mkdir()

        real_open = Path.open

        def _full_disk(self: Path, *args: Any, **kwargs: Any) -> Any:
            if self.name == "a.txt":
                raise OSError(28, "No space left on device")
            return real_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", _full_disk)
        # A plain OSError, not translated into the client's 400/422.
        with pytest.raises(OSError) as exc_info:
            extract_archive(zipfile.ZipFile(io.BytesIO(data)), root, IngestConfig())
        assert exc_info.value.errno == 28


# --------------------------------------------------------------------------- #
# Members that clash on one path -> 422 unsafe_member_name
# --------------------------------------------------------------------------- #


def _assert_unsafe_member(resp: Any) -> None:
    assert resp.status_code == 422, resp.text
    err = resp.json()["error"]
    assert err["code"] == "zip_guard_violation"
    assert err["details"]["reason"] == "unsafe_member_name"


class TestClashingMembers:
    def test_exact_duplicate_name_is_refused(
        self, client: TestClient, capsule_dir: Path
    ) -> None:
        data = _zip(
            [
                ("capsule.yaml", _manifest("dup-run")),
                ("outputs/result.json", b'{"score": 1}'),
                ("outputs/result.json", b'{"score": 99}'),
            ]
        )
        _assert_unsafe_member(_upload(client, data))
        _assert_nothing_published(capsule_dir, "dup-run")

    def test_dot_segment_alias_is_refused(self, client: TestClient, capsule_dir: Path) -> None:
        data = _zip(
            [
                ("capsule.yaml", _manifest("alias-run")),
                ("outputs/result.json", b"first"),
                ("outputs/./result.json", b"second"),
            ]
        )
        resp = _upload(client, data)
        _assert_unsafe_member(resp)
        assert resp.json()["error"]["details"]["member"] == "outputs/./result.json"
        _assert_nothing_published(capsule_dir, "alias-run")

    def test_file_then_directory_clash(self, client: TestClient, capsule_dir: Path) -> None:
        data = _zip(
            [
                ("capsule.yaml", _manifest("fd-run")),
                ("outputs", b"i am a file"),
                ("outputs/x.txt", b"i need outputs/ to be a directory"),
            ]
        )
        _assert_unsafe_member(_upload(client, data))
        _assert_nothing_published(capsule_dir, "fd-run")

    def test_directory_then_file_clash(self, client: TestClient, capsule_dir: Path) -> None:
        data = _zip(
            [
                ("capsule.yaml", _manifest("df-run")),
                ("outputs/x.txt", b"makes outputs/ a directory"),
                ("outputs", b"then claims it as a file"),
            ]
        )
        _assert_unsafe_member(_upload(client, data))
        _assert_nothing_published(capsule_dir, "df-run")

    def test_name_too_long_for_the_filesystem(
        self, client: TestClient, capsule_dir: Path
    ) -> None:
        data = _zip(
            [("capsule.yaml", _manifest("long-run")), ("outputs/" + "a" * 300, b"x")]
        )
        _assert_unsafe_member(_upload(client, data))
        _assert_nothing_published(capsule_dir, "long-run")

    def test_directory_entries_and_distinct_paths_still_extract(self, tmp_path: Path) -> None:
        """Edge: explicit directory entries are not files, so they never clash."""
        data = _zip(
            [
                ("outputs/", b""),
                ("outputs/a.txt", b"a"),
                ("outputs/sub/", b""),
                ("outputs/sub/b.txt", b"b"),
                ("capsule.yaml", b"m"),
            ]
        )
        root = tmp_path / "x"
        root.mkdir()
        extract_archive(zipfile.ZipFile(io.BytesIO(data)), root, IngestConfig())
        written = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
        assert written == ["capsule.yaml", "outputs/a.txt", "outputs/sub/b.txt"]
