"""ADR-0217: automated pg-dump restore — unit tier (fake binaries, fake psycopg).

The real-Postgres cycle lives in tests/metadata_store/test_backup_pg_restore.py
(testcontainers). Here: pre-flight refusal semantics, safety dump, pg_restore
argv contract, DSN hygiene in failures, missing-binary error, and the honest
count-skip for sets that predate recorded counts.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

from novafabric.backup import restore
from novafabric.backup.create import create_backup
from novafabric.backup.models import BackupManifest
from novafabric.backup.restore import (
    PgRestoreNotFoundError,
    RestoreError,
    _verify_pg_counts,
    restore_backup,
)

FAKE_DSN = "postgresql://nova:sup3r-secret-pw@db.example.internal:5432/novadb"


@pytest.fixture()
def _no_signing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    from novafabric.registry.store import get_connection, init_schema

    home = tmp_path / "pg-home"
    home.mkdir()
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    return home


@pytest.fixture()
def fake_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fake pg_dump + pg_restore on PATH; pg_restore records its argv."""
    bindir = tmp_path / "fake-bin"
    bindir.mkdir()
    dump = bindir / "pg_dump"
    dump.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "pg_dump (PostgreSQL) 16.3"; exit 0; fi\n'
        'out=""\nprev=""\n'
        'for a in "$@"; do\n'
        '  if [ "$prev" = "--file" ]; then out="$a"; fi\n'
        '  prev="$a"\n'
        "done\n"
        'printf "PGDMP-fake-custom-format" > "$out"\n'
    )
    dump.chmod(0o755)
    restore = bindir / "pg_restore"
    restore.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "pg_restore (PostgreSQL) 16.3"; exit 0; fi\n'
        'if [ "$1" = "--list" ]; then echo "215; 1259 16390 TABLE public runs nova"; exit 0; fi\n'
        'prev=""\n'
        'for a in "$@"; do\n'
        '  if [ "$prev" = "--file" ]; then echo "SELECT 1;" > "$a"; exit 0; fi\n'
        '  prev="$a"\n'
        "done\n"
        f'echo "$@" > {bindir}/pg_restore.argv\n'
    )
    restore.chmod(0o755)
    psql = bindir / "psql"
    psql.write_text(
        "#!/bin/sh\n"
        f'echo "$@" > {bindir}/psql.argv\n'
        'prev=""\n'
        'for a in "$@"; do\n'
        f'  if [ "$prev" = "--file" ]; then cp "$a" {bindir}/psql.sql; fi\n'
        '  prev="$a"\n'
        "done\n"
    )
    psql.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    return bindir


def _fake_psycopg(monkeypatch: pytest.MonkeyPatch, table_count: int) -> None:
    """Install a fake psycopg whose connect() reports *table_count* tables."""

    class FakeError(Exception):
        pass

    class FakeResult:
        def __init__(self, value: int) -> None:
            self._value = value

        def fetchone(self) -> tuple[int]:
            return (self._value,)

    class FakeConn:
        def execute(self, query: str, *args: object) -> FakeResult:
            return FakeResult(table_count)

        def __enter__(self) -> "FakeConn":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    fake = types.ModuleType("psycopg")
    fake.connect = lambda dsn: FakeConn()  # type: ignore[attr-defined]
    fake.Error = FakeError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake)


@pytest.fixture()
def pg_set(home: Path, tmp_path: Path, _no_signing: None, fake_bin: Path) -> Path:
    return create_backup(
        tmp_path / "pg-set.tar.gz", home=home, profile="pg", dsn=FAKE_DSN
    ).archive_path


def _stub_pg_verifies(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the live-DB verification steps (exercised in the container tier)."""
    from novafabric.backup.models import RestoreStepResult

    monkeypatch.setattr(
        "novafabric.backup.restore._run_pg_migrations",
        lambda dsn: RestoreStepResult(name="pg-migrations", ok=True, detail="stub"),
    )
    monkeypatch.setattr(
        "novafabric.backup.restore._verify_pg_counts",
        lambda dsn, manifest: RestoreStepResult(
            name="verify-db-counts", ok=True, detail="stub"
        ),
    )
    monkeypatch.setattr(
        "novafabric.backup.restore._verify_pg_rls",
        lambda dsn: RestoreStepResult(name="verify-rls", ok=True, detail="stub"),
    )


def test_pg_restore_flow_argv_and_dump_never_lands_in_home(
    pg_set: Path, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_psycopg(monkeypatch, table_count=0)
    _stub_pg_verifies(monkeypatch)
    target = tmp_path / "target-home"
    out = restore_backup(pg_set, home=target, dsn=FAKE_DSN)
    assert out.ok is True, [s for s in out.steps if not s.ok]

    argv = (fake_bin / "pg_restore.argv").read_text()
    for flag in (
        "--clean",
        "--if-exists",
        "--single-transaction",
        "--no-owner",
        "--no-privileges",
        "--dbname",
    ):
        assert flag in argv
    assert not (target / "db.pgdump").exists()  # DB member never lands in home
    names = [s.name for s in out.steps]
    assert "check-target-db" in names and "pg-restore" in names
    assert names.index("pg-restore") < names.index("migrations")
    # The DSN appears nowhere in any step detail.
    assert all(FAKE_DSN not in s.detail for s in out.steps)


def test_refuse_non_empty_target_without_force(
    pg_set: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_psycopg(monkeypatch, table_count=7)
    target = tmp_path / "target-home"
    with pytest.raises(RestoreError, match="not empty"):
        restore_backup(pg_set, home=target, dsn=FAKE_DSN)
    assert not target.exists()  # nothing touched


def _stub_schema_state(monkeypatch: pytest.MonkeyPatch, extensions: list) -> None:
    state = {"public": ("pg_database_owner", [("PUBLIC", "USAGE", False)])}
    monkeypatch.setattr(restore, "_schema_state", lambda dsn, schemas: (extensions, state))


def test_force_takes_safety_dump_first(
    pg_set: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_psycopg(monkeypatch, table_count=7)
    _stub_pg_verifies(monkeypatch)
    _stub_schema_state(monkeypatch, extensions=[])
    target = tmp_path / "target-home"
    out = restore_backup(pg_set, home=target, dsn=FAKE_DSN, force=True)
    assert out.ok is True, [s for s in out.steps if not s.ok]
    step = next(s for s in out.steps if s.name == "safety-dump")
    assert step.ok
    assert out.moved_aside is not None
    dump = Path(out.moved_aside) / "db.pre-restore.pgdump"
    assert dump.read_bytes() == b"PGDMP-fake-custom-format"


def test_force_over_tables_replaces_the_dump_schemas_in_one_psql_transaction(
    pg_set: Path, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_psycopg(monkeypatch, table_count=7)
    _stub_pg_verifies(monkeypatch)
    _stub_schema_state(monkeypatch, extensions=[])
    out = restore_backup(pg_set, home=tmp_path / "target-home", dsn=FAKE_DSN, force=True)
    assert out.ok is True, [s for s in out.steps if not s.ok]

    argv = (fake_bin / "psql.argv").read_text()
    assert "--single-transaction" in argv and "ON_ERROR_STOP=1" in argv
    assert "sup3r-secret-pw" not in argv  # the password goes through the environment
    script = (fake_bin / "psql.sql").read_text()
    reset, _, dump = script.partition('GRANT USAGE ON SCHEMA "public" TO PUBLIC;\n')
    assert reset.splitlines() == [
        'DROP SCHEMA IF EXISTS "public" CASCADE;',
        'CREATE SCHEMA "public";',
        'ALTER SCHEMA "public" OWNER TO "pg_database_owner";',
    ]
    assert dump == "SELECT 1;\n"
    assert not (fake_bin / "pg_restore.argv").exists()  # no pg_restore --clean


def test_force_refuses_a_dump_schema_that_holds_an_extension(
    pg_set: Path, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_psycopg(monkeypatch, table_count=7)
    _stub_pg_verifies(monkeypatch)
    _stub_schema_state(monkeypatch, extensions=[("citext", "public")])
    out = restore_backup(pg_set, home=tmp_path / "target-home", dsn=FAKE_DSN, force=True)
    step = next(s for s in out.steps if s.name == "pg-restore")
    assert out.ok is False and step.ok is False
    assert "citext (schema public)" in step.detail and "target unchanged" in step.detail
    assert not (fake_bin / "psql.argv").exists()  # nothing ran against the database


def test_force_without_psql_is_a_named_error(
    pg_set: Path, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_psycopg(monkeypatch, table_count=7)
    _stub_pg_verifies(monkeypatch)
    _stub_schema_state(monkeypatch, extensions=[])
    (fake_bin / "psql").unlink()
    monkeypatch.setenv("PATH", str(fake_bin))
    with pytest.raises(restore.PsqlNotFoundError, match="postgresql-client"):
        restore_backup(pg_set, home=tmp_path / "target-home", dsn=FAKE_DSN, force=True)


@pytest.mark.parametrize(
    ("toc", "schemas"),
    [
        ("215; 1259 16390 TABLE public runs nova\n", ["public"]),
        ("6; 2615 16400 SCHEMA - audit nova\n7; 1259 16401 TABLE audit log nova\n", ["audit"]),
        (
            "6; 2615 16400 SCHEMA - audit nova\n9; 0 16390 TABLE DATA public runs nova\n",
            ["audit", "public"],
        ),
        ("8; 2606 16391 FK CONSTRAINT public runs runs_fk nova\n", ["public"]),
        ("3; 3079 16385 EXTENSION - citext \n", []),
        ("5; 2615 16390 SCHEMA - pg_temp_x nova\n", []),
        (";\n; Archive created at 2026-12-18\n", []),
    ],
)
def test_dump_schemas_from_the_toc(toc: str, schemas: list[str]) -> None:
    assert restore._dump_schemas(toc) == schemas


def test_schema_reset_keeps_a_schema_the_dump_creates_to_the_dump() -> None:
    sql = restore._schema_reset_sql(
        ["audit", "public"],
        {"audit"},
        {"public": ("pg_database_owner", None), "audit": ("nova", [("app", "USAGE", False)])},
    )
    assert sql.splitlines() == [
        'DROP SCHEMA IF EXISTS "audit" CASCADE;',
        'DROP SCHEMA IF EXISTS "public" CASCADE;',
        'CREATE SCHEMA "public";',
        'ALTER SCHEMA "public" OWNER TO "pg_database_owner";',
    ]


def test_pg_restore_failure_scrubs_dsn(
    pg_set: Path, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (fake_bin / "pg_restore").write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "pg_restore (PostgreSQL) 16.3"; exit 0; fi\n'
        f'echo "connection to {FAKE_DSN} failed" >&2\n'
        "exit 1\n"
    )
    (fake_bin / "pg_restore").chmod(0o755)
    _fake_psycopg(monkeypatch, table_count=0)
    _stub_pg_verifies(monkeypatch)
    target = tmp_path / "target-home"
    out = restore_backup(pg_set, home=target, dsn=FAKE_DSN)
    assert out.ok is False
    step = next(s for s in out.steps if s.name == "pg-restore")
    assert step.ok is False
    assert FAKE_DSN not in step.detail
    assert "<dsn redacted>" in step.detail
    assert "rolled back" in step.detail  # single-transaction failure semantics


def test_missing_pg_restore_binary_is_a_named_error(
    pg_set: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_psycopg(monkeypatch, table_count=0)
    _stub_pg_verifies(monkeypatch)
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    with pytest.raises(PgRestoreNotFoundError, match="postgresql-client"):
        restore_backup(pg_set, home=tmp_path / "target-home", dsn=FAKE_DSN)


def test_old_set_without_counts_skips_honestly() -> None:
    manifest = BackupManifest(
        set_id="01OLD",
        created_at="2026-07-16T00:00:00+00:00",
        profile="pg-dump",
        nova_version="0.63.0",
        members=[],
    )
    step = _verify_pg_counts(FAKE_DSN, manifest)
    assert step.ok is True
    assert "skipped" in step.detail


class TestVerifyRlsChecksTheRoleSplit:
    """The restore's RLS proof must include the check the other two depend on.

    ``verify_force_rls`` and ``verify_policy_text`` both ask table-level
    questions. ``BYPASSRLS`` is a *role* attribute, and Postgres skips row-level
    security entirely for a role that has it — so both table checks still pass,
    truthfully, while no policy is ever applied. Verifying only those two is not
    a weaker proof of tenant isolation; it is a proof that goes vacuous under
    exactly the condition the role check exists to detect.

    ADR-0229 names all three verifiers. ``_verify_pg_rls`` called two.
    """

    @staticmethod
    def _patch(monkeypatch, *, roles):
        import contextlib

        import novafabric.metadata_store.rls as rls

        class _Store:
            def __init__(self, dsn): pass
            def bootstrap(self): pass

        @contextlib.contextmanager
        def _connect(dsn):
            yield object()

        monkeypatch.setattr(
            "novafabric.metadata_store.postgres.PostgresMetadataStore", _Store
        )
        monkeypatch.setattr("psycopg.connect", _connect)
        # Both table-level checks pass — that is the whole point of the case.
        monkeypatch.setattr(rls, "verify_force_rls", lambda c, t: dict.fromkeys(t, True))
        monkeypatch.setattr(rls, "verify_policy_text", lambda c, t: dict.fromkeys(t, True))
        monkeypatch.setattr(rls, "verify_role_split", lambda c: roles)

    def test_app_role_with_bypassrls_fails_the_step(self, monkeypatch) -> None:
        self._patch(
            monkeypatch,
            roles={"novafabric_app_bypassrls": True, "novafabric_migrator_bypassrls": True},
        )
        result = restore._verify_pg_rls("postgresql://x/y")
        assert result.ok is False, (
            "restore reported RLS verified while novafabric_app can bypass every "
            "policy it just confirmed"
        )
        assert "BYPASSRLS" in result.detail

    def test_missing_app_role_fails_rather_than_passes(self, monkeypatch) -> None:
        """Absence is not proof of absence of the attribute."""
        self._patch(monkeypatch, roles={"novafabric_migrator_bypassrls": True})
        result = restore._verify_pg_rls("postgresql://x/y")
        assert result.ok is False

    def test_correct_role_split_still_passes(self, monkeypatch) -> None:
        """The new check must not turn a healthy restore red."""
        self._patch(
            monkeypatch,
            roles={"novafabric_app_bypassrls": False, "novafabric_migrator_bypassrls": True},
        )
        result = restore._verify_pg_rls("postgresql://x/y")
        assert result.ok is True, result.detail
        assert "without BYPASSRLS" in result.detail


# --- #207: client/server major-version skew --------------------------------
# Measured 2026-11-20 against a postgres:16 server with the postgres:16/17/18
# client images: pg_restore 17+ fails on `SET transaction_timeout = 0` whatever
# pg_dump wrote the set, and pg_restore 16 cannot read a 17+ archive
# ("unsupported version (1.16) in file header"). Restore must succeed or say so.

_TT_ERROR = (
    'pg_restore: error: could not execute query: ERROR:  unrecognized configuration '
    'parameter "transaction_timeout"'
)


def _fake_tool(path: Path, version: str, *, stderr: str = "", rc: int = 0) -> None:
    path.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo "{version}"; exit 0; fi\n'
        + (f"echo '{stderr}' >&2\n" if stderr else "")
        + f"exit {rc}\n"
    )
    path.chmod(0o755)


@pytest.mark.parametrize(
    ("text", "major"),
    [
        ("pg_restore (PostgreSQL) 17.12 (Debian 17.12-1.pgdg13+1)", 17),
        ("pg_dump (PostgreSQL) 16.10 (Ubuntu 16.10-0ubuntu0.24.04.1)", 16),
        ("pg_dump (PostgreSQL) 18.7", 18),
        ("", None),
        (None, None),
        ("not a version", None),
    ],
)
def test_pg_major_parses_tool_version_output(text: str | None, major: int | None) -> None:
    assert restore._pg_major(text) == major


def test_newer_pg_restore_than_server_names_both_versions(
    pg_set: Path, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_tool(
        fake_bin / "pg_restore", "pg_restore (PostgreSQL) 17.12", stderr=_TT_ERROR, rc=1
    )
    _fake_psycopg(monkeypatch, table_count=0)
    _stub_pg_verifies(monkeypatch)
    monkeypatch.setattr(restore, "_pg_server_major", lambda dsn: 16)
    out = restore_backup(pg_set, home=tmp_path / "target-home", dsn=FAKE_DSN)
    assert out.ok is False
    step = next(s for s in out.steps if s.name == "pg-restore")
    assert "transaction_timeout" in step.detail  # the real cause stays visible
    assert "pg_restore 17 is newer than the target server (PostgreSQL 16)" in step.detail
    assert "postgresql-client-16" in step.detail
    assert "rolled back" in step.detail
    assert FAKE_DSN not in step.detail


def test_archive_newer_than_pg_restore_names_both_versions(
    home: Path, fake_bin: Path, tmp_path: Path, _no_signing: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dump = fake_bin / "pg_dump"
    dump.write_text(dump.read_text().replace("16.3", "18.7"))
    pg_set = create_backup(
        tmp_path / "pg18-set.tar.gz", home=home, profile="pg", dsn=FAKE_DSN
    ).archive_path
    _fake_tool(
        fake_bin / "pg_restore",
        "pg_restore (PostgreSQL) 16.3",
        stderr="pg_restore: error: unsupported version (1.16) in file header",
        rc=1,
    )
    _fake_psycopg(monkeypatch, table_count=0)
    _stub_pg_verifies(monkeypatch)
    monkeypatch.setattr(restore, "_pg_server_major", lambda dsn: 16)
    out = restore_backup(pg_set, home=tmp_path / "target-home", dsn=FAKE_DSN)
    step = next(s for s in out.steps if s.name == "pg-restore")
    assert step.ok is False
    assert "dumped by pg_dump 18" in step.detail
    assert "pg_restore 16 cannot read a newer archive" in step.detail
    assert "newer than the target server" not in step.detail  # 16 vs 16 is fine


def test_skewed_restore_that_succeeds_carries_no_mismatch_hint(
    pg_set: Path, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A newer client is not refused up front: if pg_restore succeeds, so does the step."""
    _fake_tool(fake_bin / "pg_restore", "pg_restore (PostgreSQL) 18.7")
    _fake_psycopg(monkeypatch, table_count=0)
    _stub_pg_verifies(monkeypatch)

    def _no_probe(dsn: str) -> int:
        raise AssertionError("server version is probed only to explain a failure")

    monkeypatch.setattr(restore, "_pg_server_major", _no_probe)
    out = restore_backup(pg_set, home=tmp_path / "target-home", dsn=FAKE_DSN)
    step = next(s for s in out.steps if s.name == "pg-restore")
    assert step.ok is True
    assert "version mismatch" not in step.detail


def test_server_major_probe_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_psycopg(monkeypatch, table_count=0)  # fake connection has no .info
    assert restore._pg_server_major(FAKE_DSN) is None


# --- pg-migrations runs BOTH Alembic tracks (ADR-0211 D4) ---------------------


def _stub_tracks(
    monkeypatch: pytest.MonkeyPatch,
    *,
    metadata: tuple[bool, str] = (True, "alembic upgrade head complete (backend=postgres)"),
    registry: object = "p0002",
) -> list[tuple[str, str]]:
    """Stub both track runners; *registry* is a head revision or an exception to raise."""
    calls: list[tuple[str, str]] = []

    def _metadata(backend: str, *, dsn: str | None = None, revision: str = "head"):
        calls.append(("metadata", backend))
        return metadata

    def _registry(backend: str, url: str, *, script_dir: Path | None = None):
        calls.append(("registry", backend))
        if isinstance(registry, BaseException):
            raise registry
        return registry

    monkeypatch.setattr("novafabric.metadata_store.cli.run_alembic_upgrade", _metadata)
    monkeypatch.setattr(
        "novafabric.migrations.registry_track.upgrade_registry_to_head", _registry
    )
    return calls


def test_pg_migrations_runs_metadata_and_registry_tracks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _stub_tracks(monkeypatch)
    step = restore._run_pg_migrations(FAKE_DSN)
    assert step.ok is True
    assert calls == [("metadata", "postgres"), ("registry", "postgres")]
    assert "metadata track:" in step.detail
    assert "registry track:" in step.detail
    assert "head=p0002" in step.detail


def test_pg_migrations_fails_when_registry_track_fails_without_echoing_dsn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DuplicateTable(Exception):
        pass

    _stub_tracks(
        monkeypatch, registry=DuplicateTable(f"relation exists; url={FAKE_DSN}")
    )
    step = restore._run_pg_migrations(FAKE_DSN)
    assert step.ok is False
    assert "registry track:" in step.detail
    assert "DuplicateTable" in step.detail
    assert "nova db upgrade --track registry --backend postgres" in step.detail
    assert FAKE_DSN not in step.detail
    assert "sup3r-secret-pw" not in step.detail


def test_pg_migrations_fails_when_registry_scripts_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.migrations.registry_track import RegistryMigrationsUnavailableError

    _stub_tracks(
        monkeypatch,
        registry=RegistryMigrationsUnavailableError("Registry migration scripts not found"),
    )
    step = restore._run_pg_migrations(FAKE_DSN)
    assert step.ok is False
    assert "registry migrations unavailable" in step.detail


def test_pg_migrations_metadata_failure_still_runs_and_reports_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _stub_tracks(
        monkeypatch, metadata=(False, "alembic exited 1: <dsn redacted> refused")
    )
    step = restore._run_pg_migrations(FAKE_DSN)
    assert step.ok is False, "a failed metadata track must fail the step"
    assert ("registry", "postgres") in calls
    assert "alembic exited 1" in step.detail
    assert "head=p0002" in step.detail
