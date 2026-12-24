"""Put ``tenant_id`` in the key of ``signatures``, on both backends.

The key was ``(run_id, signature_hash)``. Two tenants can hold the same run (a shared
or copied capsule), and then the second one's signature was ignored as a duplicate of
the first one's. The stores do this at bootstrap and the migrations (``v006`` on
Postgres, ``v002`` on SQLite) run the same code, so it does not matter which is first.
"""

from __future__ import annotations

import sqlite3

OLD_KEY = ("run_id", "signature_hash")
TENANT_KEY = ("run_id", "tenant_id", "signature_hash")

#: Does nothing when the key already holds ``tenant_id``. No row is copied, so
#: row-level security cannot hide one from it. The tables of an earlier bootstrap allow a
#: row without a tenant, which a key cannot hold: it is counted and named, and the block
#: changes nothing. The count is made only then, because a role under row-level security
#: may not be able to read the rows that the key change itself does see.
PG_KEY_BY_TENANT = f"""
DO $$ DECLARE found text; BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_index i
    JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
    WHERE i.indrelid = 'signatures'::regclass AND i.indisprimary AND a.attname = 'tenant_id'
  ) THEN
    ALTER TABLE signatures
      DROP CONSTRAINT signatures_pkey,
      ADD CONSTRAINT signatures_pkey PRIMARY KEY ({", ".join(TENANT_KEY)});
  END IF;
EXCEPTION WHEN not_null_violation THEN
  IF row_security_active('signatures') THEN
    found := 'one or more rows';
  ELSE
    SELECT count(*) || ' row(s)' INTO found FROM signatures WHERE tenant_id IS NULL;
  END IF;
  RAISE EXCEPTION USING ERRCODE = 'not_null_violation', MESSAGE = 'signatures holds '
    || found || ' with no tenant_id, and the new key needs one. Nothing was changed. '
    || 'As a superuser or a role with BYPASSRLS, give each its tenant (UPDATE signatures '
    || 'SET tenant_id = ... WHERE tenant_id IS NULL) or delete it, then run this again.';
END $$
"""


class SignatureKeyError(RuntimeError):
    """A signature does not fit the key asked for; nothing was changed."""


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def rekey_sqlite_signatures(conn: sqlite3.Connection, key: tuple[str, ...]) -> None:
    """Rebuild ``signatures`` with *key* as its primary key, keeping every row.

    SQLite cannot change a key in place. Everything, the ``CREATE`` and ``DROP``
    included, is in one write transaction that the caller commits: an interrupted
    rebuild leaves the old table as it was. Does nothing without a table, or when the
    key is right.

    Raises:
        SignatureKeyError: two rows would have the same key. Names the first.
    """
    if _key(conn) in ((), key):
        return  # no such table, or the usual case: no write lock on every start
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    if _key(conn) == key:  # another process did it while this one waited
        return
    columns = ", ".join(key)
    # A NULL is never equal to another in a SQLite key.
    present = " AND ".join(f"{column} IS NOT NULL" for column in key)
    clash = conn.execute(
        f"SELECT {columns} FROM signatures WHERE {present} "  # noqa: S608
        f"GROUP BY {columns} HAVING COUNT(*) > 1 LIMIT 1"
    ).fetchone()
    if clash is not None:
        raise SignatureKeyError(
            f"signatures holds more than one row for ({columns}) = "
            f"({', '.join(str(value) for value in clash)}), and that key can hold only one. "
            "Nothing was changed."
        )
    info = conn.execute("PRAGMA table_info(signatures)").fetchall()
    shape = [
        f"{_quoted(name)} {kind}{' NOT NULL' if notnull else ''}"
        for _, name, kind, notnull, _, _ in (tuple(row) for row in info)
    ]
    conn.execute(f"CREATE TABLE signatures_rekeyed ({', '.join(shape)}, PRIMARY KEY ({columns}))")
    names = ", ".join(_quoted(tuple(row)[1]) for row in info)
    conn.execute(
        f"INSERT INTO signatures_rekeyed ({names}) SELECT {names} FROM signatures"  # noqa: S608
    )
    conn.execute("DROP TABLE signatures")
    conn.execute("ALTER TABLE signatures_rekeyed RENAME TO signatures")


def _key(conn: sqlite3.Connection) -> tuple[str, ...]:
    """The primary-key columns of ``signatures``, in key order."""
    rows = [tuple(row) for row in conn.execute("PRAGMA table_info(signatures)")]
    return tuple(row[1] for row in sorted(rows, key=lambda row: row[5]) if row[5])
