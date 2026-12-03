"""The schema-skew guard's operator text, and the container migration path.

L2 — E-SKEW-EMPTY told the operator to run ``nova db upgrade --backend
postgres`` WITHOUT ``--track registry``. ``nova db upgrade`` defaults to
``--track metadata`` (the MetadataStore tier, ``NOVAFABRIC_METADATA_DSN``), so
following the fix text migrated a different schema and left the guarded
registry database exactly as empty as before. Every remediation the guard
prints must name the track the guard checks.

Container migration path: the Docker entrypoint and the Helm init container
migrate BOTH tracks in server mode against the SAME database the server's guard
reads (``NOVAFABRIC_METADATA_DSN`` and ``NOVAFABRIC_POSTGRES_DSN`` point at it).
That used to stamp the MetadataStore head into the shared ``alembic_version``
table, a revision the registry track does not know, so the guard classified the
database ``ahead_or_foreign``. The MetadataStore track now keeps its own version
table (``alembic_version_metadata``), and the guard passes. The Postgres variant
of this check lives in ``tests/metadata_store/test_metadata_version_table_postgres.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.server import schema_skew
from novafabric.server.schema_skew import (
    STATUS_AHEAD,
    STATUS_BEHIND,
    STATUS_OK,
    SkewReport,
    compare_revisions,
    empty_backend_message,
)


def test_empty_backend_fix_names_the_registry_track() -> None:
    msg = empty_backend_message("postgres")
    assert "nova db upgrade --track registry --backend postgres" in msg
    # The bare command is the MetadataStore track — it must not be the advice.
    assert "`nova db upgrade --backend postgres`" not in msg


@pytest.mark.parametrize("status", [STATUS_BEHIND])
def test_every_upgrade_remediation_names_the_registry_track(status: str) -> None:
    report = SkewReport(
        status=status,  # type: ignore[arg-type]
        backend="postgres",
        track="registry",
        db_revision="p0001",
        head_revision="p0003",
        detail="",
    )
    assert "--track registry" in report.remediation
    assert "--track registry" in schema_skew.behind_message(report)


def _metadata_track(backend: str) -> Path:
    import novafabric.metadata_store as ms

    return Path(ms.__file__).parent / "migrations" / backend


def test_a_database_migrated_by_the_container_entrypoint_passes_the_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both tracks in one database, in the container's order, then the guard."""
    from alembic import command
    from alembic.config import Config

    from novafabric.migrations.registry_track import upgrade_registry_to_head

    db = tmp_path / "shared.db"
    monkeypatch.setenv("NOVAFABRIC_METADATA_DB_PATH", str(db))
    cfg = Config()
    cfg.set_main_option("script_location", str(_metadata_track("sqlite")))
    command.upgrade(cfg, "head")  # the MetadataStore track runs first
    upgrade_registry_to_head("sqlite", f"sqlite:///{db}")

    report = compare_revisions("sqlite", db)
    assert report.status == STATUS_OK, report
    assert report.status != STATUS_AHEAD
