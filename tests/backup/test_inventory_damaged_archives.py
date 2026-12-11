"""A damaged archive is one ``ok=False`` row, never a failed listing.

``list_backup_sets`` promises that an unreadable archive "is reported with
``ok=False`` and a reason rather than skipped silently". It caught ``TarError``,
``OSError``, ``JSONDecodeError``, ``ValidationError`` and ``KeyError`` only, so a
truncated ``.tar.gz`` (``EOFError`` from inside tarfile), manifest bytes that are
not UTF-8 (``UnicodeDecodeError``) or deeply nested JSON (``RecursionError``)
escaped, and ``GET /api/infra/backups`` answered 500 for every set in the
directory.
"""

from __future__ import annotations

import io
import json
import os
import tarfile
from pathlib import Path
from typing import Any, Iterator

import pytest

from novafabric.backup.create import MANIFEST_NAME
from novafabric.backup.inventory import BackupSetSummary, list_backup_sets


def _manifest(set_id: str) -> bytes:
    return json.dumps(
        {
            "set_id": set_id,
            "created_at": "2026-12-01T10:00:00+00:00",
            "nova_version": "0.110.0",
            "members": [
                {"path": "capsules/x.bin", "sha256": "a" * 64, "size_bytes": 1, "kind": "blob"}
            ],
        }
    ).encode("utf-8")


def _archive(directory: Path, name: str, manifest: bytes, payload: bytes = b"") -> Path:
    path = directory / f"nova-backup-{name}.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo(MANIFEST_NAME)
        info.size = len(manifest)
        tar.addfile(info, io.BytesIO(manifest))
        if payload:
            blob = tarfile.TarInfo("capsules/x.bin")
            blob.size = len(payload)
            tar.addfile(blob, io.BytesIO(payload))
    return path


def _truncated(directory: Path, name: str, keep: int | None = None) -> Path:
    # Incompressible payload, so the cut lands inside the deflate stream.
    path = _archive(directory, name, _manifest(name), payload=os.urandom(256 * 1024))
    data = path.read_bytes()
    path.write_bytes(data[: keep if keep is not None else len(data) // 2])
    return path


def _by_name(directory: Path) -> dict[str, BackupSetSummary]:
    sets, _ = list_backup_sets(directory)
    return {s.filename: s for s in sets}


def test_a_truncated_archive_is_an_error_row(tmp_path: Path) -> None:
    good = _archive(tmp_path, "GOOD", _manifest("GOOD"))
    cut = _truncated(tmp_path, "CUT")

    rows = _by_name(tmp_path)

    assert rows[good.name].ok is True
    assert rows[cut.name].ok is False
    assert rows[cut.name].error


def test_a_non_utf8_manifest_is_an_error_row(tmp_path: Path) -> None:
    bad = _archive(tmp_path, "LATIN1", b'{"set_id": "caf\xe9"}')

    row = _by_name(tmp_path)[bad.name]

    assert row.ok is False
    assert row.error is not None and "UnicodeDecodeError" in row.error


def test_a_deeply_nested_manifest_is_an_error_row(tmp_path: Path) -> None:
    bad = _archive(tmp_path, "DEEP", b"[" * 200_000 + b"]" * 200_000)

    row = _by_name(tmp_path)[bad.name]

    assert row.ok is False
    assert row.error


def test_a_manifest_that_is_not_an_object_is_an_error_row(tmp_path: Path) -> None:
    bad = _archive(tmp_path, "LIST", b"[1, 2, 3]")

    row = _by_name(tmp_path)[bad.name]

    assert row.ok is False


@pytest.fixture
def client(tmp_path: Path) -> Iterator[Any]:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    runs = tmp_path / "runs"
    runs.mkdir()
    app = create_app(
        token="test-token-1234567890abcdef",
        capsule_dir=runs,
        db_path=tmp_path / "r.db",
        static_dir=None,
    )
    with TestClient(app) as c:
        yield c


def test_the_endpoint_lists_good_sets_beside_a_truncated_one(
    client: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    _archive(backups, "GOOD", _manifest("GOOD"))
    _truncated(backups, "CUT", keep=4096)
    monkeypatch.setenv("NOVA_BACKUP_DIR", str(backups))

    res = client.get(
        "/api/infra/backups",
        headers={
            "host": "127.0.0.1:4321",
            "Authorization": "Bearer test-token-1234567890abcdef",
        },
    )

    assert res.status_code == 200
    body = res.json()
    assert body["count"] == 2
    assert sorted(row["ok"] for row in body["backups"]) == [False, True]
