"""Canonical RLS policy helpers for the NovaFabric MetadataStore.

All SET LOCAL / current_setting(...) / FORCE ROW LEVEL SECURITY text is confined
to this package (FR-13). The CI grep gate enforces this constraint.

SET LOCAL over session-scoped SET is the canonical pgBouncer + RLS pattern (citation
resolved 2026-05-27, ADR-0050/ADR-0052): session-scoped SET leaks across pgBouncer
transaction-mode connections, while SET LOCAL is transaction-scoped and safe under
connection pooling. Sources: PostgreSQL docs §SET LOCAL
(https://www.postgresql.org/docs/current/sql-set.html — "The effects of SET LOCAL
last only till the end of the current transaction"); pganalyze — Using Postgres Row
Level Security in Ruby on Rails
(https://pganalyze.com/blog/postgres-row-level-security-ruby-rails — "use SET LOCAL
and do everything inside a transaction ... to prevent user and role settings from
leaking across requests"); Crunchy Data — Row Level Security for Tenants in Postgres
(https://www.crunchydata.com/blog/row-level-security-for-tenants-in-postgres).
"""
from __future__ import annotations

from typing import Any

import psycopg

TENANT_SCOPED_TABLES = ("runs", "capsules", "signatures", "retention_policies")

# FR-10: canonical policy qual — both USING and WITH CHECK must match this form.
# Verified against Postgres 16-alpine via pg_get_expr() on a live testcontainer:
#
#   SELECT pg_get_expr(polqual, polrelid)
#   FROM pg_policy WHERE polname = 'tenant_isolation' LIMIT 1
#
# Returns: "(tenant_id = (current_setting('app.current_tenant_id'::text))::uuid)"
#
# Note: pg_get_expr() normalises the expression; the ::text cast on the GUC key
# and the surrounding parentheses are added by Postgres during deparse.
CANONICAL_POLICY_QUAL = "(tenant_id = (current_setting('app.current_tenant_id'::text))::uuid)"


def _store_schema(conn: psycopg.Connection[Any], schema: str | None) -> str | None:
    """The schema the store's tables live in: *schema*, else ``current_schema()``.

    The store creates its tables unqualified and sets no ``search_path``, so they land
    in the connection's ``current_schema()``. ``None`` means no schema on the search
    path exists, so the store's tables cannot exist either.
    """
    if schema is not None:
        return schema
    row = conn.execute("SELECT current_schema()").fetchone()
    return None if row is None or row[0] is None else str(row[0])


def verify_force_rls(
    conn: psycopg.Connection[Any], tables: tuple[str, ...], *, schema: str | None = None
) -> dict[str, bool]:
    """Return {table_name: bool} — True only when row security is ENABLED *and* FORCED.

    ``relforcerowsecurity`` alone enforces nothing: FORCE only extends an enabled policy set to
    the table owner, so FORCE without ENABLE (``relrowsecurity`` false) leaves every row
    visible to every role (review storage-backup-19).

    Only tables in the store's schema (:func:`_store_schema`) count. Matched by name
    alone, a same-named table in another schema could stand in for the store's own; a
    table not found in that schema is left out, which callers read as a failure.
    """
    target = _store_schema(conn, schema)
    if target is None:
        return {}
    rows = conn.execute(
        "SELECT n.nspname, c.relname, c.relrowsecurity, c.relforcerowsecurity"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE c.relname = ANY(%s) AND n.nspname = %s",
        (list(tables), target),
    ).fetchall()
    # The schema is checked again here, not only in SQL: a row from any other
    # schema must never decide the answer.
    return {row[1]: bool(row[2]) and bool(row[3]) for row in rows if row[0] == target}


def verify_policy_text(
    conn: psycopg.Connection[Any], tables: tuple[str, ...], *, schema: str | None = None
) -> dict[str, bool]:
    """Return {table_name: bool} — True if the policy's USING *and* WITH CHECK match the
    canonical form.

    The comment on :data:`CANONICAL_POLICY_QUAL` always said both must match, but only
    ``polqual`` (USING) was compared, so a drifted ``WITH CHECK (true)`` — which lets any
    tenant write rows into any other — passed (review storage-backup-19).

    Only policies on tables in the store's schema count (see :func:`verify_force_rls`).

    Every other **permissive** policy on the table makes it ``False``: Postgres ORs
    permissive policies together, so a second one (``USING (true)``, carried in by a
    restored dump or added by hand) opens every tenant's rows however canonical
    ``tenant_isolation`` is. Restrictive policies only narrow access and are allowed.
    """
    target = _store_schema(conn, schema)
    if target is None:
        return {}
    rows = conn.execute(
        """SELECT n.nspname, c.relname, p.polname, p.polpermissive,
                  pg_get_expr(p.polqual, p.polrelid) AS qual,
                  pg_get_expr(p.polwithcheck, p.polrelid) AS withcheck
           FROM pg_policy p
           JOIN pg_class c ON c.oid = p.polrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE c.relname = ANY(%s) AND n.nspname = %s""",
        (list(tables), target),
    ).fetchall()
    canonical: dict[str, bool] = {}
    widened: set[str] = set()
    for nspname, relname, polname, permissive, qual, withcheck in rows:
        if nspname != target:
            continue
        if polname == "tenant_isolation":
            canonical[relname] = (
                qual == CANONICAL_POLICY_QUAL and withcheck == CANONICAL_POLICY_QUAL
            )
        elif permissive is not False:  # unknown counts as widening
            widened.add(relname)
    return {table: ok and table not in widened for table, ok in canonical.items()}


def verify_role_split(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    """Return role audit dict with novafabric_app_bypassrls and novafabric_migrator_bypassrls.

    Each value is True when the role skips row-level security: it has ``BYPASSRLS``
    **or** is a superuser. Postgres never applies row security to a superuser, ``FORCE``
    included, so a superuser ``novafabric_app`` with ``NOBYPASSRLS`` defeats every
    policy just as ``BYPASSRLS`` does. A role that is not found is left out, which
    callers read as a failure.
    """
    rows = conn.execute(
        "SELECT rolname, rolbypassrls, rolsuper FROM pg_roles"
        " WHERE rolname IN ('novafabric_app', 'novafabric_migrator')"
    ).fetchall()
    result: dict[str, Any] = {}
    for row in rows:
        # Unknown (NULL) counts as bypassing: never True-by-default for isolation.
        bypasses = row[1] is None or row[2] is None or bool(row[1]) or bool(row[2])
        if row[0] == "novafabric_app":
            result["novafabric_app_bypassrls"] = bypasses
        elif row[0] == "novafabric_migrator":
            result["novafabric_migrator_bypassrls"] = bypasses
    return result
