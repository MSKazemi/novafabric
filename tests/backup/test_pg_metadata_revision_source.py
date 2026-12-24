"""A pg backup records the MetadataStore revision, never the registry track's stamp.

The MetadataStore track keeps its stamp in ``alembic_version_metadata``; a
database no build with that table has migrated still holds it in
``alembic_version``. In a database shared with the registry track,
``alembic_version`` holds the registry stamp (``p0003``) instead, so the
fallback accepts only a MetadataStore revision (``v001``…) and otherwise
records nothing.

No Postgres here: a fake ``psycopg`` serves each version table's content.
"""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

_MISSING = object()  # the table does not exist


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _Tx:
    def __enter__(self) -> _Tx:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def _fake_psycopg(tables: dict[str, object]) -> types.ModuleType:
    mod = types.ModuleType("psycopg")
    error = type("Error", (Exception,), {})

    class _Conn:
        isolation_level: Any = None

        def __enter__(self) -> _Conn:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def execute(self, sql: str) -> _Cursor:
            if "pg_export_snapshot" in sql:
                return _Cursor(("00000003-0000001B-1",))
            if sql.startswith("SELECT version_num FROM "):
                value = tables.get(sql.rsplit(" ", 1)[-1], _MISSING)
                if value is _MISSING:
                    raise error("relation does not exist")
                return _Cursor(None if value is None else (value,))
            return _Cursor((0,))

        def transaction(self) -> _Tx:
            return _Tx()

        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    mod.Error = error  # type: ignore[attr-defined]
    mod.IsolationLevel = types.SimpleNamespace(REPEATABLE_READ="REPEATABLE_READ")  # type: ignore[attr-defined]
    mod.connect = lambda dsn, **_: _Conn()  # type: ignore[attr-defined]
    return mod


CASES = [
    # (alembic_version_metadata, alembic_version, recorded revision)
    pytest.param("v005", "p0003", "v005", id="own-table-wins"),
    pytest.param(_MISSING, "v004", "v004", id="legacy-metadata-stamp"),
    pytest.param(_MISSING, "p0003", None, id="registry-stamp-never-recorded"),
    pytest.param(None, "p0003", None, id="empty-own-table-registry-stamp"),
    pytest.param(_MISSING, _MISSING, None, id="no-version-table"),
]


def _tables(own: object, shared: object) -> dict[str, object]:
    return {"alembic_version_metadata": own, "alembic_version": shared}


@pytest.mark.parametrize(("own", "shared", "expected"), CASES)
def test_snapshot_path_records_only_a_metadata_revision(
    own: object, shared: object, expected: str | None, tmp_path: Path
) -> None:
    from novafabric.backup import create

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        Path(argv[argv.index("--file") + 1]).write_bytes(b"PGDMP")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with (
        patch.dict(sys.modules, {"psycopg": _fake_psycopg(_tables(own, shared))}),
        patch.object(create.shutil, "which", return_value="/usr/bin/pg_dump"),
        patch.object(create.subprocess, "run", side_effect=fake_run),
    ):
        revision, _counts = create._dump_with_consistent_counts(
            "postgresql://nova@db/nova", tmp_path / "d.dump"
        )
    assert revision == expected


@pytest.mark.parametrize(("own", "shared", "expected"), CASES)
def test_fallback_path_records_only_a_metadata_revision(
    own: object, shared: object, expected: str | None
) -> None:
    from novafabric.backup import create

    with patch.dict(sys.modules, {"psycopg": _fake_psycopg(_tables(own, shared))}):
        revision, _counts = create._pg_verification_fields("postgresql://nova@db/nova")
    assert revision == expected
