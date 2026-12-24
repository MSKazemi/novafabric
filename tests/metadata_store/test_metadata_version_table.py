"""The MetadataStore track keeps its own Alembic version table (SQLite tier).

Both Alembic tracks used to keep their stamp in the default ``alembic_version``
table. Pointed at one database (the bundled compose stack and the Helm chart do
this in server mode), the second track to run overwrote the first one's stamp,
and the next run of the first failed with "Can't locate revision". The registry
track keeps ``alembic_version`` (the server's schema-skew guard reads it); the
MetadataStore track now keeps ``alembic_version_metadata``. A stamp an earlier
build left in ``alembic_version`` is moved once, and an ambiguous state is
refused rather than guessed at.

These tests put both tracks in ONE SQLite file to reproduce the shared-database
case without a Postgres server; the Postgres tier is covered by
``test_metadata_version_table_postgres.py``.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from novafabric.metadata_store.version_table import (
    METADATA_VERSION_TABLE,
    SHARED_VERSION_TABLE,
    AmbiguousMetadataStampError,
    move_legacy_metadata_stamp,
)
from novafabric.migrations.registry_track import script_head, upgrade_registry_to_head
from novafabric.server import schema_skew

_MIGRATIONS = (
    Path(__file__).resolve().parents[2] / "src" / "novafabric" / "metadata_store" / "migrations"
)
_UPGRADE_GUIDE = Path(__file__).resolve().parents[2] / "docs" / "ops" / "upgrade-guide.md"

#: The reverse move documented in docs/ops/upgrade-guide.md §4b for rolling a
#: MetadataStore-only database back to a build without the per-track table.
#: ``test_the_documented_reverse_move_is_the_one_tested`` keeps the two in step.
REVERSE_MOVE_SQL = (
    "CREATE TABLE IF NOT EXISTS alembic_version (\n"
    "    version_num VARCHAR(32) NOT NULL,\n"
    "    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)\n"
    ");",
    "INSERT INTO alembic_version (version_num)\n"
    "    SELECT version_num FROM alembic_version_metadata;",
    "DROP TABLE alembic_version_metadata;",
)


def _metadata_head(backend: str) -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS / backend))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    assert head is not None
    return head


def _upgrade_metadata(
    db: Path, monkeypatch: pytest.MonkeyPatch, revision: str = "head"
) -> None:
    """Run the MetadataStore SQLite track in-process (its env.py, unmodified)."""
    from alembic import command
    from alembic.config import Config

    monkeypatch.setenv("NOVAFABRIC_METADATA_DB_PATH", str(db))
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS / "sqlite"))
    command.upgrade(cfg, revision)


def _upgrade_registry(db: Path) -> None:
    upgrade_registry_to_head("sqlite", f"sqlite:///{db}")


def _stamps(db: Path, table: str) -> list[str] | None:
    """Rows of *table*, or None when the table does not exist."""
    conn = sqlite3.connect(db)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if not exists:
            return None
        return sorted(r[0] for r in conn.execute(f"SELECT version_num FROM {table}"))  # noqa: S608
    finally:
        conn.close()


def _exec(db: Path, *statements: str) -> None:
    conn = sqlite3.connect(db)
    try:
        with conn:
            for statement in statements:
                conn.execute(statement)
    finally:
        conn.close()


def _legacy_database(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A database as an earlier build leaves it: MetadataStore stamp in alembic_version.

    ``v001`` was the only revision of this track while the version table was shared.
    """
    _upgrade_metadata(db, monkeypatch, "v001")
    _exec(db, *REVERSE_MOVE_SQL)
    assert _stamps(db, SHARED_VERSION_TABLE) == ["v001"]
    assert _stamps(db, METADATA_VERSION_TABLE) is None


# --- fresh databases ---------------------------------------------------------


def test_a_fresh_database_is_stamped_in_the_metadata_table_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "metadata.db"
    _upgrade_metadata(db, monkeypatch)
    assert _stamps(db, METADATA_VERSION_TABLE) == [_metadata_head("sqlite")]
    assert _stamps(db, SHARED_VERSION_TABLE) is None


@pytest.mark.parametrize("order", ["metadata-first", "registry-first"])
def test_both_tracks_share_one_database_in_either_order(
    order: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "shared.db"
    if order == "metadata-first":
        _upgrade_metadata(db, monkeypatch)
        _upgrade_registry(db)
    else:
        _upgrade_registry(db)
        _upgrade_metadata(db, monkeypatch)
    # Re-running either track is a no-op that keeps the other's stamp.
    _upgrade_metadata(db, monkeypatch)
    _upgrade_registry(db)

    assert _stamps(db, SHARED_VERSION_TABLE) == [script_head("sqlite")]
    assert _stamps(db, METADATA_VERSION_TABLE) == [_metadata_head("sqlite")]
    report = schema_skew.compare_revisions("sqlite", db)
    assert report.status == schema_skew.STATUS_OK, report


# --- the one-time move ------------------------------------------------------


def test_a_legacy_stamp_is_moved_once_and_the_tables_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "legacy.db"
    _legacy_database(db, monkeypatch)
    _exec(db, "INSERT INTO retention_policies (tenant_id, policy_json) VALUES ('t1', '{}')")

    _upgrade_metadata(db, monkeypatch)
    assert _stamps(db, METADATA_VERSION_TABLE) == [_metadata_head("sqlite")]
    assert _stamps(db, SHARED_VERSION_TABLE) == []  # emptied, not dropped

    # Already moved: a second run changes nothing.
    _upgrade_metadata(db, monkeypatch)
    assert _stamps(db, METADATA_VERSION_TABLE) == [_metadata_head("sqlite")]
    assert _stamps(db, SHARED_VERSION_TABLE) == []

    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT count(*) FROM retention_policies").fetchone() == (1,)
    finally:
        conn.close()


def test_the_metadata_track_must_run_first_on_a_legacy_shared_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Why the container runs the MetadataStore track before the registry track."""
    from alembic.util import CommandError

    db = tmp_path / "legacy-shared.db"
    _legacy_database(db, monkeypatch)
    with pytest.raises(CommandError, match="Can't locate revision"):
        _upgrade_registry(db)

    _upgrade_metadata(db, monkeypatch)
    _upgrade_registry(db)
    assert _stamps(db, SHARED_VERSION_TABLE) == [script_head("sqlite")]
    assert _stamps(db, METADATA_VERSION_TABLE) == [_metadata_head("sqlite")]
    assert schema_skew.compare_revisions("sqlite", db).status == schema_skew.STATUS_OK


def test_a_registry_stamp_is_never_moved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "registry-only.db"
    _upgrade_registry(db)
    _upgrade_metadata(db, monkeypatch)
    assert _stamps(db, SHARED_VERSION_TABLE) == [script_head("sqlite")]
    assert _stamps(db, METADATA_VERSION_TABLE) == [_metadata_head("sqlite")]


# --- ambiguous states are refused --------------------------------------------


def test_both_tables_holding_a_metadata_stamp_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "both.db"
    _upgrade_metadata(db, monkeypatch)
    head = _metadata_head("sqlite")
    _exec(
        db,
        "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)",
        f"INSERT INTO alembic_version VALUES ('{head}')",
    )
    with pytest.raises(AmbiguousMetadataStampError, match="upgrade-guide.md section 4b"):
        _upgrade_metadata(db, monkeypatch)
    # Nothing was changed.
    assert _stamps(db, SHARED_VERSION_TABLE) == [head]
    assert _stamps(db, METADATA_VERSION_TABLE) == [head]


def test_a_metadata_stamp_next_to_another_row_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "two-rows.db"
    _legacy_database(db, monkeypatch)
    registry_head = script_head("sqlite")
    _exec(db, f"INSERT INTO alembic_version VALUES ('{registry_head}')")
    with pytest.raises(AmbiguousMetadataStampError, match="expected exactly one"):
        _upgrade_metadata(db, monkeypatch)
    assert _stamps(db, SHARED_VERSION_TABLE) == sorted(
        ["v001", str(registry_head)]
    )
    assert _stamps(db, METADATA_VERSION_TABLE) is None


def test_the_refusal_reaches_the_cli_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``nova db upgrade`` and restore run the track as a child process."""
    from novafabric.metadata_store.cli import run_alembic_upgrade

    db = tmp_path / "both-cli.db"
    _upgrade_metadata(db, monkeypatch)
    _exec(
        db,
        "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)",
        f"INSERT INTO alembic_version VALUES ('{_metadata_head('sqlite')}')",
    )
    monkeypatch.setenv("NOVAFABRIC_METADATA_DB_PATH", str(db))
    ok, detail = run_alembic_upgrade("sqlite")
    assert not ok
    assert "Refusing to migrate" in detail


# --- the move function itself ------------------------------------------------


def _engine(db: Path):  # type: ignore[no-untyped-def]
    from sqlalchemy import create_engine

    return create_engine(f"sqlite:///{db}")


def test_move_reports_each_state(tmp_path: Path) -> None:
    from alembic.runtime.migration import MigrationContext

    db = tmp_path / "unit.db"
    engine = _engine(db)
    known = {"v001"}
    with engine.connect() as conn:
        with conn.begin():
            result = move_legacy_metadata_stamp(conn, known)
        assert (result.action, result.revision) == ("nothing_to_move", None)
    # The move leaves the version table in place, so Alembic never creates it.
    assert _stamps(db, METADATA_VERSION_TABLE) == []
    with engine.connect() as conn:
        with conn.begin():
            conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('v001')")
        with conn.begin():
            result = move_legacy_metadata_stamp(conn, known)
        assert (result.action, result.revision) == ("moved", "v001")

        with conn.begin():
            result = move_legacy_metadata_stamp(conn, known)
        assert (result.action, result.revision) == ("already_moved", "v001")

        # Alembic reads the table the move created as its own version table.
        ctx = MigrationContext.configure(conn, opts={"version_table": METADATA_VERSION_TABLE})
        assert ctx.get_current_revision() == "v001"
    engine.dispose()


def test_a_failed_move_leaves_both_tables_as_they_were(tmp_path: Path) -> None:
    db = tmp_path / "rollback.db"
    engine = _engine(db)
    with engine.connect() as conn:
        with conn.begin():
            conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('v001')")
            conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('p0003')")
        with pytest.raises(AmbiguousMetadataStampError), conn.begin():
            move_legacy_metadata_stamp(conn, {"v001"})
    engine.dispose()
    assert _stamps(db, SHARED_VERSION_TABLE) == ["p0003", "v001"]
    assert _stamps(db, METADATA_VERSION_TABLE) is None


def test_the_documented_reverse_move_is_the_one_tested() -> None:
    # The guide indents the block inside a list item; compare modulo whitespace.
    guide = " ".join(_UPGRADE_GUIDE.read_text(encoding="utf-8").split())
    for statement in REVERSE_MOVE_SQL:
        flat = " ".join(statement.split())
        assert flat in guide, f"upgrade-guide §4b no longer shows:\n{statement}"


# --- the one-time notice -----------------------------------------------------

_NOTICE = (
    "moved the MetadataStore stamp v001 from alembic_version to alembic_version_metadata (one-time)"
)


def test_the_move_is_announced_once_at_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    db = tmp_path / "notice.db"
    _legacy_database(db, monkeypatch)
    with caplog.at_level(logging.WARNING, logger="novafabric.metadata_store.version_table"):
        _upgrade_metadata(db, monkeypatch)
    notices = [r for r in caplog.records if _NOTICE in r.getMessage()]
    assert len(notices) == 1
    assert notices[0].levelno == logging.WARNING

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="novafabric.metadata_store.version_table"):
        _upgrade_metadata(db, monkeypatch)  # already moved: silent
    assert _NOTICE not in caplog.text


def _alembic_child(db: Path) -> subprocess.Popen[str]:
    """``alembic upgrade head`` for the SQLite MetadataStore track, as ``nova db upgrade`` runs it."""
    from novafabric.metadata_store.cli import _alembic_argv

    env = {**os.environ, "NOVAFABRIC_METADATA_DB_PATH": str(db)}
    return subprocess.Popen(
        _alembic_argv(_MIGRATIONS / "sqlite" / "alembic.ini", "head"),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_the_notice_reaches_stderr_without_any_logging_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child configures no logging; WARNING still reaches the init-container log."""
    db = tmp_path / "stderr.db"
    _legacy_database(db, monkeypatch)
    child = _alembic_child(db)
    _out, err = child.communicate(timeout=120)
    assert child.returncode == 0, err
    assert _NOTICE in err


# --- concurrent runs -----------------------------------------------------------


@pytest.mark.parametrize("attempt", range(3))
def test_two_concurrent_runs_on_a_legacy_database_both_succeed(
    attempt: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BEGIN IMMEDIATE serializes the move: the second run sees it already done."""
    db = tmp_path / f"concurrent-{attempt}.db"
    _legacy_database(db, monkeypatch)
    children = [_alembic_child(db), _alembic_child(db)]
    results = [child.communicate(timeout=120) for child in children]
    for child, (_out, err) in zip(children, results):
        assert child.returncode == 0, err
    assert sum(_NOTICE in err for _out, err in results) == 1
    assert _stamps(db, METADATA_VERSION_TABLE) == [_metadata_head("sqlite")]
    assert _stamps(db, SHARED_VERSION_TABLE) == []
