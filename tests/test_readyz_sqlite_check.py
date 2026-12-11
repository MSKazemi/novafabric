"""The /readyz ``db`` check must read the SQLite file, not just open a handle.

``SELECT 1`` never reads the database, so a corrupt or non-database file at
the registry path reported ``"ok"``. ``PRAGMA schema_version`` reads the header.
A69: the file is opened read-only and a missing registry is reported as
``"not_created"`` (still ready), never created by the probe.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from novafabric.server.observability import (
    CHECK_FAIL,
    CHECK_NOT_CREATED,
    CHECK_OK,
    check_sqlite_db,
    readiness_response,
)


def _real_db(path: Path) -> Path:
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.commit()
    finally:
        conn.close()
    return path


def test_a_real_database_is_ok(tmp_path: Path) -> None:
    assert check_sqlite_db(_real_db(tmp_path / "registry.db")) == CHECK_OK


def test_a_non_database_file_fails(tmp_path: Path) -> None:
    junk = tmp_path / "registry.db"
    junk.write_bytes(b"this is not an sqlite database\n" * 256)
    assert check_sqlite_db(junk) == CHECK_FAIL


def test_a_database_with_a_clobbered_header_fails(tmp_path: Path) -> None:
    path = _real_db(tmp_path / "registry.db")
    data = bytearray(path.read_bytes())
    data[:16] = b"X" * 16  # the "SQLite format 3\0" magic
    path.write_bytes(bytes(data))
    assert check_sqlite_db(path) == CHECK_FAIL


def test_a_missing_registry_is_not_created_and_is_never_created(tmp_path: Path) -> None:
    """A69: the probe is read-only; a missing file is reported, not created."""
    path = tmp_path / "fresh.db"
    assert check_sqlite_db(path) == CHECK_NOT_CREATED
    assert not path.exists()


def test_a_missing_parent_directory_is_not_created_and_creates_nothing(tmp_path: Path) -> None:
    parent = tmp_path / "no-such-dir"
    assert check_sqlite_db(parent / "registry.db") == CHECK_NOT_CREATED
    assert not parent.exists()


def test_a_missing_registry_keeps_readiness_ready(tmp_path: Path) -> None:
    response = readiness_response({"db": lambda: check_sqlite_db(tmp_path / "fresh.db")})
    assert response.status_code == 200
    assert b'"db":"not_created"' in response.body


def test_the_probe_does_not_write_to_an_existing_registry(tmp_path: Path) -> None:
    path = _real_db(tmp_path / "registry.db")
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    assert check_sqlite_db(path) == CHECK_OK
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert not (tmp_path / "registry.db-journal").exists()


def test_a_directory_at_the_registry_path_fails(tmp_path: Path) -> None:
    path = tmp_path / "registry.db"
    path.mkdir()
    assert check_sqlite_db(path) == CHECK_FAIL


def test_a_path_with_uri_special_characters_is_read(tmp_path: Path) -> None:
    """The path goes into a file: URI; ``?`` and ``#`` must not truncate it."""
    path = _real_db(tmp_path / "reg?istry#1.db")
    assert check_sqlite_db(path) == CHECK_OK


def test_readiness_is_degraded_for_a_corrupt_database(tmp_path: Path) -> None:
    junk = tmp_path / "registry.db"
    junk.write_bytes(b"\x00\xff" * 2048)
    response = readiness_response({"db": lambda: check_sqlite_db(junk)})
    assert response.status_code == 503
    assert b'"db":"fail"' in response.body
