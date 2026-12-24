"""The MetadataStore track's own Alembic version table, and the one-time stamp move.

NovaFabric has two Alembic tracks: the **registry** track (repo-root
``alembic/``, revisions ``p000N``/``s000N``, checked by the server's schema-skew
guard) and the **MetadataStore** track (``metadata_store/migrations/``,
revisions ``v00N``). In server mode both can point at the same Postgres
database. They used to share Alembic's default ``alembic_version`` table, so
whichever track ran last overwrote the other's stamp and the next run of the
other track failed with "Can't locate revision".

The registry track keeps ``alembic_version`` (the skew guard reads it, and
nothing about it changes). The MetadataStore track keeps its stamp in
:data:`METADATA_VERSION_TABLE`. A database stamped by an earlier build holds its
MetadataStore stamp in ``alembic_version``; :func:`move_legacy_metadata_stamp`
moves it, once, before the MetadataStore migrations run. It never guesses: a
state it cannot classify is refused with :class:`AmbiguousMetadataStampError`.

The caller owns the transaction: run the move inside ``connection.begin()`` (or
Alembic's own migration transaction) so the copy and the delete commit together
or not at all. Concurrent runs are serialized at the start of that transaction:
on Postgres by a transaction-scoped advisory lock (:data:`MIGRATION_LOCK_KEY`),
on SQLite by ``BEGIN IMMEDIATE``. Two init containers started together therefore
run one after the other instead of racing to create the version table.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:  # pragma: no cover - typing only
    from alembic.script import ScriptDirectory
    from sqlalchemy.engine import Connection

#: Where the MetadataStore track keeps its stamp.
METADATA_VERSION_TABLE = "alembic_version_metadata"
#: Alembic's default table. The registry track keeps its stamp here.
SHARED_VERSION_TABLE = "alembic_version"
#: Where an operator finds the manual checks and the reverse move.
RECOVERY_DOC = "docs/ops/upgrade-guide.md section 4b"
#: Postgres advisory-lock key that serializes the migration runs of both tracks and
#: ``PostgresMetadataStore.bootstrap``
#: (ASCII "NOVAMETA"; any fixed bigint works, it only has to be the same everywhere).
MIGRATION_LOCK_KEY = 0x4E4F56414D455441

_log = logging.getLogger(__name__)

MoveAction = Literal["moved", "already_moved", "nothing_to_move"]


class AmbiguousMetadataStampError(RuntimeError):
    """The two version tables disagree; the move refuses rather than guess."""


@dataclass(frozen=True)
class StampMoveResult:
    """What :func:`move_legacy_metadata_stamp` did.

    ``moved``: the MetadataStore stamp was copied from ``alembic_version`` into
    :data:`METADATA_VERSION_TABLE` and deleted from ``alembic_version``.
    ``already_moved``: :data:`METADATA_VERSION_TABLE` holds the stamp and
    ``alembic_version`` holds no MetadataStore revision (a no-op).
    ``nothing_to_move``: neither table holds a MetadataStore stamp (a fresh
    database, or one only the registry track has stamped).
    """

    action: MoveAction
    revision: str | None


def _read_stamps(connection: Connection, table: str) -> list[str]:
    from sqlalchemy import inspect, text  # noqa: PLC0415

    if not inspect(connection).has_table(table):
        return []
    rows = connection.execute(text(f"SELECT version_num FROM {table}")).fetchall()  # noqa: S608
    return [str(row[0]) for row in rows if row[0] is not None]


def _serialize(connection: Connection) -> None:
    """Make concurrent migration runs wait for each other, until this transaction ends."""
    from sqlalchemy import text  # noqa: PLC0415

    dialect = connection.dialect.name
    if dialect == "postgresql":
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK_KEY})
    elif dialect == "sqlite":
        # pysqlite opens its transaction lazily (deferred) on the first write, so
        # two processes could both read the old stamp. Take the write lock now.
        raw = connection.connection.dbapi_connection
        if raw is not None and not getattr(raw, "in_transaction", True):
            connection.exec_driver_sql("BEGIN IMMEDIATE")


def _create_metadata_version_table(connection: Connection) -> None:
    """Create the table, if absent, with the exact shape Alembic gives a version table.

    ``IF NOT EXISTS`` (not a check-then-create) so a run that lost a race never
    fails on a table another run has just created.
    """
    connection.exec_driver_sql(
        f"CREATE TABLE IF NOT EXISTS {METADATA_VERSION_TABLE} ("
        "version_num VARCHAR(32) NOT NULL, "
        f"CONSTRAINT {METADATA_VERSION_TABLE}_pkc PRIMARY KEY (version_num))"
    )


def move_legacy_metadata_stamp(
    connection: Connection, metadata_revisions: Collection[str]
) -> StampMoveResult:
    """Move a MetadataStore stamp out of ``alembic_version``, once, or refuse.

    Takes the migration lock first (see the module docstring) and leaves
    :data:`METADATA_VERSION_TABLE` in place, created if absent, so Alembic never
    has to create it itself.

    Args:
        connection: an open SQLAlchemy connection inside a transaction the
            caller commits (``with connection.begin(): ...``) and in which
            nothing has been executed yet.
        metadata_revisions: every revision id of the MetadataStore track being
            run (from its script directory). Only these count as a
            MetadataStore stamp; anything else in ``alembic_version`` (the
            registry track's ``p000N``/``s000N``) is left alone.

    Raises:
        AmbiguousMetadataStampError: both tables hold a MetadataStore stamp, or
            ``alembic_version`` holds a MetadataStore revision next to other
            rows. Neither state has one right answer.
    """
    _serialize(connection)
    known = set(metadata_revisions)
    shared = _read_stamps(connection, SHARED_VERSION_TABLE)
    own = _read_stamps(connection, METADATA_VERSION_TABLE)
    legacy = [rev for rev in shared if rev in known]

    if not legacy:
        _create_metadata_version_table(connection)
        if own:
            return StampMoveResult("already_moved", own[0])
        return StampMoveResult("nothing_to_move", None)

    if own:
        raise AmbiguousMetadataStampError(
            f"Refusing to migrate: both {SHARED_VERSION_TABLE} ({', '.join(shared)}) "
            f"and {METADATA_VERSION_TABLE} ({', '.join(own)}) hold a MetadataStore "
            "stamp, so it is not clear which one describes the tables. Inspect both "
            f"tables and keep exactly one stamp; see {RECOVERY_DOC}."
        )
    if len(shared) != 1:
        raise AmbiguousMetadataStampError(
            f"Refusing to migrate: {SHARED_VERSION_TABLE} holds {len(shared)} rows "
            f"({', '.join(shared)}), a MetadataStore revision among them; expected "
            f"exactly one. Inspect the table before migrating; see {RECOVERY_DOC}."
        )

    from sqlalchemy import text  # noqa: PLC0415

    revision = legacy[0]
    _create_metadata_version_table(connection)
    connection.execute(
        text(f"INSERT INTO {METADATA_VERSION_TABLE} (version_num) VALUES (:rev)"),  # noqa: S608
        {"rev": revision},
    )
    connection.execute(
        text(f"DELETE FROM {SHARED_VERSION_TABLE} WHERE version_num = :rev"),  # noqa: S608
        {"rev": revision},
    )
    return StampMoveResult("moved", revision)


def log_if_moved(result: StampMoveResult) -> None:
    """Announce a move at WARNING, so it shows without any logging configuration.

    Alembic's ``env.py`` configures no handler; Python's last-resort handler
    still prints WARNING records to stderr, which is the init-container log.
    """
    if result.action == "moved":
        _log.warning(
            "moved the MetadataStore stamp %s from %s to %s (one-time)",
            result.revision,
            SHARED_VERSION_TABLE,
            METADATA_VERSION_TABLE,
        )


def script_revisions(script: ScriptDirectory) -> set[str]:
    """Every revision id in an Alembic ``ScriptDirectory``."""
    return {rev.revision for rev in script.walk_revisions()}
