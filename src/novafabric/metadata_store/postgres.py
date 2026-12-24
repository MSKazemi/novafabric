"""PostgresMetadataStore — production MetadataStore implementation.

Uses psycopg3 (psycopg>=3.2) with per-transaction SET LOCAL tenant GUC isolation.

Security invariant (FR-07, FR-12, gap-006):
  ``begin_tenant_context()`` MUST use ``SET LOCAL app.current_tenant_id`` to scope
  the tenant GUC to the current transaction.  A session-scoped GUC assignment
  (i.e. without LOCAL) would leak the tenant context across connection reuse in
  pgBouncer session pooling — the gap-006 cross-tenant leak vector.

  A CI grep gate (FR-07) verifies that no bare session-scoped GUC assignment
  appears in this file.

  Citation resolved 2026-05-27 (ADR-0050/ADR-0052): SET LOCAL is the documented
  pgBouncer + RLS pattern per PostgreSQL docs §SET LOCAL
  (https://www.postgresql.org/docs/current/sql-set.html), the pganalyze RLS guide
  (https://pganalyze.com/blog/postgres-row-level-security-ruby-rails), and the
  Supabase Row Level Security docs
  (https://supabase.com/docs/guides/database/postgres/row-level-security).
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Generator
from uuid import UUID

import psycopg
import psycopg.rows

from novafabric._pg_statement_timeout import (
    apply_local_statement_timeout,
    is_statement_timeout,
    resolve_statement_timeout_ms,
)
from novafabric.metadata_store._keyset import (
    RUNS_ORDER_BY,
    parse_store_cursor,
    seek_predicate,
    timestamp_key,
    utc_if_naive,
    validate_typed_key,
)
from novafabric.metadata_store._signature_key import PG_KEY_BY_TENANT
from novafabric.metadata_store.interface import (
    MetadataQueryTimeoutError,
    MetadataStore,
    RLSContextMissing,
)
from novafabric.metadata_store.version_table import MIGRATION_LOCK_KEY
from novafabric.server.pagination import encode_keyset_cursor

# Module-level ContextVar so each asyncio task / thread gets its own active connection.
# Using an instance attribute would break under concurrent request handling.
_active_conn_var: ContextVar[psycopg.Connection[Any] | None] = ContextVar(
    "_active_conn", default=None
)

# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------

_DDL_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id            UUID,
    tenant_id         UUID,
    event_type        TEXT,
    global_run_id     UUID,
    -- NOT NULL DEFAULT NOW() mirrors the migrated table, where started_at is
    -- the partition key and cannot be null.
    started_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status            TEXT DEFAULT 'pending',
    world_size        BIGINT,
    expected_children BIGINT,
    children_arrived  BIGINT DEFAULT 0,
    -- (run_id, tenant_id, started_at) matches the shape v004 leaves behind
    -- (RFC-0001). bootstrap() uses CREATE TABLE IF NOT EXISTS, so whichever ran
    -- first wins silently — keeping the two definitions in step is what stops a
    -- store built one way from meeting code that expects the other.
    PRIMARY KEY (run_id, tenant_id, started_at)
);

CREATE TABLE IF NOT EXISTS capsules (
    capsule_uri  TEXT PRIMARY KEY,
    run_id       UUID,
    tenant_id    UUID
);

CREATE TABLE IF NOT EXISTS signatures (
    run_id         UUID,
    tenant_id      UUID,
    signature_hash TEXT,
    payload_json   JSONB,
    PRIMARY KEY (run_id, tenant_id, signature_hash)
);

CREATE TABLE IF NOT EXISTS retention_policies (
    tenant_id   UUID PRIMARY KEY,
    policy_json JSONB
);
"""

# Tenant-scoped tables that require FORCE ROW LEVEL SECURITY + tenant_isolation policy.
_TENANT_TABLES = ("runs", "capsules", "signatures", "retention_policies")

# RLS roles + policy DDL applied by bootstrap() for local-mode and test environments.
# In production, Alembic v001_init.py applies these in a managed migration.
# Roles belong to the whole server, and the bootstrap lock to one database: a first start
# in another database may create the role after the check, which is as good.
_RLS_ROLE_DDL = """
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'novafabric_app') THEN
    CREATE ROLE novafabric_app NOLOGIN NOBYPASSRLS;
  END IF;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;
END $$;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'novafabric_migrator') THEN
    CREATE ROLE novafabric_migrator NOLOGIN BYPASSRLS;
  END IF;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;
END $$;
"""


class PostgresMetadataStore(MetadataStore):
    """Production Postgres implementation of MetadataStore.

    Parameters
    ----------
    dsn:
        libpq-compatible connection string, e.g.
        ``postgresql://user:password@host:5432/dbname``.

    statement_timeout_ms:
        Bound on every statement inside ``begin_tenant_context()``, set with
        ``SET LOCAL statement_timeout``. None (default) reads
        ``NOVAFABRIC_PG_STATEMENT_TIMEOUT_MS``, else 30 000; ``0`` disables it. A
        tighter non-zero value set on the role or database is left in force.

    Thread-safety
    -------------
    The active connection is tracked in a ``contextvars.ContextVar`` so that each
    asyncio task / OS thread gets its own context.  Never pass a store instance
    across threads while a tenant context is open.
    """

    def __init__(
        self, dsn: str, *, pool: Any = None, statement_timeout_ms: int | None = None
    ) -> None:
        self.statement_timeout_ms = resolve_statement_timeout_ms(statement_timeout_ms)
        self._dsn = dsn
        # Optional psycopg_pool.ConnectionPool (ADR-0221). When set,
        # begin_tenant_context checks out from the pool instead of opening a
        # fresh connection per request. Default None → unchanged connect/close.
        self._pool = pool

    @classmethod
    def with_pool(
        cls,
        dsn: str,
        *,
        min_size: int = 1,
        max_size: int = 10,
        statement_timeout_ms: int | None = None,
    ) -> "PostgresMetadataStore":
        """Construct a store backed by an opt-in psycopg connection pool (ADR-0221).

        The pool opens connections with ``autocommit=False`` (the FR-12
        invariant) and the dict row factory. RLS tenant isolation is preserved
        because ``SET LOCAL`` is transaction-scoped: it is cleared when
        ``begin_tenant_context``'s transaction ends, before the connection is
        returned to the pool; the pool's default reset rolls back any residual
        transaction as defense-in-depth.
        """
        from psycopg_pool import ConnectionPool

        # Validate before opening the pool, so a bad value opens no connection.
        resolve_statement_timeout_ms(statement_timeout_ms)
        pool = ConnectionPool(
            conninfo=dsn,
            min_size=min_size,
            max_size=max_size,
            kwargs={"autocommit": False, "row_factory": psycopg.rows.dict_row},
            # A connection the server closed while idle (a restart, a failover) is
            # replaced here, before the request has sent anything, so this is safe for
            # writes too. Nothing is retried once the request's transaction has begun.
            check=ConnectionPool.check_connection,
            open=True,
        )
        return cls(dsn, pool=pool, statement_timeout_ms=statement_timeout_ms)

    def pool_stats(self) -> tuple[int, int] | None:
        """Return ``(in_use, size)`` for the pool, or None when no pool is set.

        Intended for sampling into the ``nova_db_pool_*`` gauges
        (``server/observability.py::set_db_pool``).
        """
        if self._pool is None:
            return None
        stats = self._pool.get_stats()
        size = int(stats.get("pool_size", 0))
        available = int(stats.get("pool_available", 0))
        return (max(size - available, 0), size)

    def close(self) -> None:
        """Close the connection pool, if one is configured."""
        if self._pool is not None:
            self._pool.close()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _connect(self) -> psycopg.Connection[Any]:
        """Open a new psycopg3 connection with dict row factory."""
        return psycopg.connect(self._dsn, row_factory=psycopg.rows.dict_row)

    def _conn(self) -> psycopg.Connection[Any]:
        """Return the active tenant-context connection or raise RLSContextMissing."""
        conn = _active_conn_var.get()
        if conn is None:
            raise RLSContextMissing(
                "No active tenant context. "
                "All DML operations must be called inside begin_tenant_context()."
            )
        return conn

    # ------------------------------------------------------------------
    # MetadataStore abstract methods
    # ------------------------------------------------------------------

    def bootstrap(self) -> None:
        """Create schema tables + RLS policies idempotently.  Safe to call on every startup.

        Applies:
        - Table DDL (IF NOT EXISTS)
        - novafabric_app / novafabric_migrator roles (IF NOT EXISTS)
        - ENABLE + FORCE ROW LEVEL SECURITY on all tenant-scoped tables
        - ``tenant_isolation`` policy (DROP IF EXISTS → CREATE for idempotency)

        In production, these are also applied by Alembic v001_init.  Calling
        bootstrap() is safe even if the migration has already run.
        """
        with self._connect() as conn:
            # Servers started together on a new database raced: ``IF NOT EXISTS`` does not
            # stop two sessions from both creating a table, and all but one failed. The
            # migrations take the same lock, so neither runs in the middle of the other.
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
            conn.execute(_DDL_SQL)
            conn.execute(PG_KEY_BY_TENANT)  # tables an earlier release created
            # Roles
            conn.execute(_RLS_ROLE_DDL)
            # Per-table RLS
            for table in _TENANT_TABLES:
                conn.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")  # noqa: S608
                conn.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")  # noqa: S608
                conn.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")  # noqa: S608
                conn.execute(
                    f"""
                    CREATE POLICY tenant_isolation ON {table}
                        USING (
                            tenant_id = current_setting('app.current_tenant_id')::uuid
                        )
                        WITH CHECK (
                            tenant_id = current_setting('app.current_tenant_id')::uuid
                        )
                    """  # noqa: S608
                )
                privileges = "SELECT, INSERT, UPDATE"
                if table in {"runs", "capsules", "signatures"}:
                    privileges += ", DELETE"
                conn.execute(
                    f"GRANT {privileges} ON TABLE {table} TO novafabric_app"  # noqa: S608
                )
                conn.execute(
                    f"GRANT ALL PRIVILEGES ON TABLE {table} TO novafabric_migrator"  # noqa: S608
                )
            conn.commit()

    @contextmanager
    def begin_tenant_context(
        self, tenant_id: UUID
    ) -> Generator["PostgresMetadataStore", None, None]:
        """Open a transaction and issue SET LOCAL app.current_tenant_id.

        Raises
        ------
        RLSContextMissing
            If the connection is in autocommit mode (FR-12).  Autocommit connections
            cannot use SET LOCAL because there is no transaction scope to bind to;
            a session-scoped SET would create the gap-006 cross-tenant GUC leak.
        """
        # Acquire from the pool (ADR-0221) when configured, else open a fresh
        # connection. The pooled connection is returned to the pool on exit; the
        # unpooled one is closed. Both go through the identical RLS body below.
        if self._pool is not None:
            pool_cm = self._pool.connection()
            conn = pool_cm.__enter__()
        else:
            pool_cm = None
            conn = self._connect()

        # FR-12 guard: autocommit connections are forbidden.
        # psycopg3 starts with autocommit=False by default, but a caller might
        # inject one (e.g. via monkeypatch in tests) or a future refactor could
        # introduce one inadvertently.  Reject early and loudly.
        if conn.autocommit:
            if pool_cm is not None:
                pool_cm.__exit__(None, None, None)
            else:
                conn.close()
            raise RLSContextMissing(
                "begin_tenant_context requires an open transaction; "
                "autocommit connections are forbidden (FR-12)."
            )

        token = _active_conn_var.set(conn)
        try:
            with conn.transaction():
                # SECURITY: SET LOCAL scopes the GUC to the current transaction.
                # Never use bare SET here — see module docstring. Because it is
                # transaction-scoped, the tenant GUC is cleared here before a
                # pooled connection is returned to the pool (ADR-0221).
                #
                # Postgres SET commands do not accept parameterised values ($1 / %s);
                # the value must be a literal string.  We sanitise tenant_id by
                # UUID-casting it first so there is no injection risk — a UUID can
                # only contain hex digits and hyphens.
                safe_tid = str(UUID(str(tenant_id)))  # re-parse to guarantee UUID format
                conn.execute(f"SET LOCAL app.current_tenant_id = '{safe_tid}'")  # noqa: S608
                # Bound every statement of this request's transaction, so one
                # slow query cannot pin a primary connection. Transaction-scoped
                # like the tenant GUC, so it never outlives the request on a
                # pooled or PgBouncer connection.
                apply_local_statement_timeout(conn, self.statement_timeout_ms)
                yield self
        except Exception as exc:
            if not is_statement_timeout(exc):
                raise
            # Never the driver error: its context can carry the statement text.
            raise MetadataQueryTimeoutError(
                "A metadata store query", self.statement_timeout_ms
            ) from None
        finally:
            _active_conn_var.reset(token)
            if pool_cm is not None:
                pool_cm.__exit__(None, None, None)
            else:
                conn.close()

    def register_run(self, run_id: UUID, tenant_id: UUID, **fields: Any) -> None:
        """Index a new run.  Idempotent on ``(run_id, tenant_id)``.

        The idempotency lives here rather than in an ``ON CONFLICT`` clause, and
        that is a consequence of partitioning, not a preference.

        ``runs`` is range-partitioned on ``started_at`` (ADR-0051), and Postgres
        requires the partition column to be part of every unique constraint on a
        partitioned table. So no key can enforce uniqueness on ``(run_id,
        tenant_id)`` alone, and ``ON CONFLICT (run_id, tenant_id)`` cannot be
        inferred — it raised ``InvalidColumnReference`` on every insert once the
        migrations reached head (issue #23). RFC-0001 widened the key to
        ``(run_id, tenant_id, started_at)``; this guard restores the documented
        contract on top of it.

        ``COALESCE`` on ``started_at`` matters too: the column is ``NOT NULL`` so
        it can route to a partition, and callers may legitimately omit it. An
        explicit ``NULL`` previously failed with "no partition of relation found
        for row" — a second defect that was hidden behind the first. A
        ``started_at`` without an offset is read as UTC.

        The first registration wins: a later one changes nothing, whatever
        ``started_at`` it carries. That holds for concurrent ones too. Two that
        overlapped both passed the ``NOT EXISTS`` probe, so the run was stored
        twice, or the second failed when both named the same ``started_at``.
        Each now takes a lock on the run until its transaction ends; other runs
        do not wait. A transaction that registers several runs should do so in
        a fixed order, or two of them can deadlock.
        """
        conn = self._conn()
        # A statement of its own: under READ COMMITTED the probe below then sees the
        # row that the previous holder of the lock committed.
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"novafabric.runs:{UUID(str(tenant_id))}:{UUID(str(run_id))}",),
        )
        conn.execute(
            """
            INSERT INTO runs
                (run_id, tenant_id, event_type, global_run_id, started_at,
                 world_size, expected_children)
            SELECT %s, %s, %s, %s, COALESCE(%s, NOW()), %s, %s
            WHERE NOT EXISTS (
                SELECT 1 FROM runs WHERE run_id = %s AND tenant_id = %s
            )
            """,
            (
                str(run_id),
                str(tenant_id),
                fields.get("event_type"),
                str(fields["global_run_id"]) if fields.get("global_run_id") else None,
                utc_if_naive(fields.get("started_at")),
                fields.get("world_size"),
                fields.get("expected_children"),
                str(run_id),
                str(tenant_id),
            ),
        )

    def lookup_run(self, run_id: UUID, tenant_id: UUID) -> dict[str, Any] | None:
        """Return run row dict or None if not found within the tenant's scope.

        An earlier release could store a run twice; the earliest row is the run, the
        one migration v004 keeps.
        """
        conn = self._conn()
        row: dict[str, Any] | None = conn.execute(
            "SELECT * FROM runs WHERE run_id = %s AND tenant_id = %s "
            "ORDER BY started_at LIMIT 1",
            (str(run_id), str(tenant_id)),
        ).fetchone()
        return row

    def query_runs(
        self,
        tenant_id: UUID,
        *,
        limit: int = 50,
        cursor: str | None = None,
        **filters: Any,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Return ``(page, next_cursor)`` using keyset (seek) pagination.

        ADR-0206 P2 (experimental) — the Postgres half, sharing its cursor
        format, seek predicate and order with ``SQLiteMetadataStore`` via
        ``metadata_store._keyset``. Rows are ordered by
        ``started_at DESC NULLS LAST, run_id DESC``; the ``run_id`` tiebreak
        makes the order total (before P2 there was none, so duplicate
        timestamps could repeat or skip rows across pages). ``next_cursor`` is
        a v1 keyset cursor ``{"v": 1, "k": [started_at, run_id]}`` naming the
        page's last row; the next page seeks strictly past it — O(page), and
        stable under concurrent inserts and deletes.

        Legacy offset cursors — the bare-integer string this method emitted
        before P2 and the base64 ``{"offset": N}`` v0 form — are served by
        ``LIMIT/OFFSET`` over the same order for one deprecation cycle
        (ADR-0188); that page returns a v1 cursor, so a walk migrates.

        Raises:
            InvalidCursorError: a non-empty cursor that is neither a valid v1
                keyset cursor (with an ISO-8601 ``started_at`` and a UUID
                ``run_id``) nor a legacy offset cursor.
            RLSContextMissing: called outside ``begin_tenant_context``.

        A run that an earlier release stored twice is listed once, by its earliest
        row, as :meth:`lookup_run` returns it. Its other row is left out of its page, which
        is then shorter than ``limit``: only a ``next_cursor`` of None ends the list.

        ``filters`` are accepted for interface compatibility and ignored.
        ``limit < 1`` is clamped to 1.
        """
        parsed = parse_store_cursor(cursor)
        page_size = max(1, limit)
        sql = "SELECT * FROM runs WHERE tenant_id = %s"
        params: list[Any] = [str(tenant_id)]
        offset = 0
        if parsed.kind == "keyset" and parsed.key is not None:
            seek_sql, seek_params = seek_predicate(
                validate_typed_key(parsed.key),
                placeholder="%s",
                started_at_cast="::timestamptz",
                run_id_cast="::uuid",
            )
            sql += f" AND {seek_sql}"
            params.extend(seek_params)
        elif parsed.kind == "offset":
            offset = parsed.offset
        sql += f" ORDER BY {RUNS_ORDER_BY} LIMIT %s OFFSET %s"
        params.extend([page_size + 1, offset])
        # Asked about the page's rows only: the same condition inside the page query
        # made Postgres join the tenant's whole table with itself for each page.
        sql = (
            f"WITH page AS MATERIALIZED ({sql}) "  # noqa: S608
            "SELECT page.*, EXISTS (SELECT 1 FROM runs AS earlier "
            "WHERE earlier.run_id = page.run_id AND earlier.tenant_id = page.tenant_id "
            "AND earlier.started_at < page.started_at) AS repeated "
            f"FROM page ORDER BY {RUNS_ORDER_BY}"
        )
        conn = self._conn()
        rows: list[dict[str, Any]] = conn.execute(sql, params).fetchall()

        has_more = len(rows) > page_size
        page = rows[:page_size]
        next_cursor: str | None = None
        if has_more:
            last = page[-1]
            next_cursor = encode_keyset_cursor(
                timestamp_key(last["started_at"]), str(last["run_id"])
            )
        return [row for row in page if not row.pop("repeated")], next_cursor

    def delete_run(self, run_id: UUID, tenant_id: UUID) -> int:
        """Remove one run's index rows (runs, capsules, signatures) in the open transaction.

        ADR-0206 P2 (experimental). Index-only and idempotent; see
        :meth:`MetadataStore.delete_run`. Atomic with the enclosing
        ``begin_tenant_context()`` transaction, so deleting several runs inside one
        context is all-or-nothing. RLS scopes every statement to the tenant; the explicit
        ``tenant_id`` predicate is defence in depth. Returns 1 when the run was there,
        also when an earlier release had stored it twice, else 0.
        """
        conn = self._conn()
        rid, tid = str(run_id), str(tenant_id)
        cur = conn.execute("DELETE FROM runs WHERE run_id = %s AND tenant_id = %s", (rid, tid))
        removed = min(cur.rowcount, 1)
        conn.execute("DELETE FROM capsules WHERE run_id = %s AND tenant_id = %s", (rid, tid))
        conn.execute("DELETE FROM signatures WHERE run_id = %s AND tenant_id = %s", (rid, tid))
        return int(removed)

    def record_signature(
        self,
        run_id: UUID,
        tenant_id: UUID,
        signature_hash: str,
        payload: dict[str, Any],
    ) -> None:
        """Index a NovaSeal signature.  Idempotent on (run_id, tenant_id, signature_hash)."""
        conn = self._conn()
        conn.execute(
            """
            INSERT INTO signatures (run_id, tenant_id, signature_hash, payload_json)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (run_id, tenant_id, signature_hash) DO NOTHING
            """,
            (
                str(run_id),
                str(tenant_id),
                signature_hash,
                json.dumps(payload),
            ),
        )

    def health_check(self) -> dict[str, Any]:
        """Return health dict with status=ok|degraded and backend=postgres."""
        try:
            with self._connect() as conn:
                conn.execute("SELECT 1")
            return {"status": "ok", "backend": "postgres"}
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "degraded",
                "backend": "postgres",
                "error": str(exc),
            }
