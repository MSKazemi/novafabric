"""Refuse a table rebuild whose copy would read only one tenant's rows.

``v002`` and ``v004`` rebuild ``runs``: build a new table, copy every row
across, drop the old table, rename. The copy is an ordinary ``SELECT`` under
``FORCE ROW LEVEL SECURITY``. For a role that does not bypass row-level
security (not superuser, no ``BYPASSRLS``; membership in
``novafabric_migrator`` does not confer it), the ``tenant_isolation`` policy
decides what the copy sees:

* tenant setting **unset**: the policy cannot be evaluated and the copy fails
  as soon as a row exists. The migration rolls back. Loud, nothing lost.
* tenant setting **set** (a role or database default, ``PGOPTIONS``, a session a
  pooler handed over): the copy sees that one tenant's rows, the old table is
  dropped with every other tenant's rows in it, and the migration reports
  success.

:func:`refuse_partial_copy` turns the second case into a refusal before
anything is created, copied or dropped. It is one ``DO`` block run through
``op.execute``: reading an unset setting raises ``undefined_object``, which the
block catches in its own sub-block, so the migration transaction stays usable.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["RECOVERY_DOC", "guard_sql", "lock_against_writes", "refuse_partial_copy"]

#: Where an operator reads which role a migration needs.
RECOVERY_DOC = "docs/ops/upgrade-guide.md section 4c"

_TABLE_NAME = re.compile(r"[a-z_][a-z0-9_]*\Z")


def guard_sql(table: str) -> str:
    """The ``DO`` block that raises when copying *table* would see one tenant only.

    Raises:
        ValueError: *table* is not a plain lower-case identifier (it is always a
            fixed name from a migration; this keeps it from ever being anything else).
    """
    if not _TABLE_NAME.match(table):
        raise ValueError(f"not a plain table name: {table!r}")
    # No apostrophes in the message: it sits inside a SQL string literal.
    return (
        "DO $$ DECLARE tenant text; BEGIN "
        f"IF row_security_active('{table}') THEN "
        "BEGIN tenant := current_setting('app.current_tenant_id'); "
        "EXCEPTION WHEN undefined_object THEN tenant := ''; END; "
        "IF tenant <> '' THEN RAISE EXCEPTION "
        f"'Refusing to rebuild {table}: row-level security applies to the migrating role "
        "and the tenant setting is set for this session, so the copy would read one "
        f"tenant and dropping the old {table} would delete the rows of every other "
        "tenant. Run the migration as a superuser or a role with BYPASSRLS and no "
        f"tenant setting; see {RECOVERY_DOC}.'; "
        "END IF; END IF; END $$"
    )


def refuse_partial_copy(op: Any, table: str) -> None:
    """Run :func:`guard_sql` for *table* through Alembic's ``op`` (or a stand-in).

    Passes when row-level security does not apply to the migrating role
    (superuser, ``BYPASSRLS``) and when the tenant setting is unset: the copy then
    fails loudly on its own if there are rows, and has nothing to lose if there
    are none. Raises (a database error, rolling the migration back) otherwise.
    """
    op.execute(guard_sql(table))


def lock_against_writes(op: Any, table: str) -> None:
    """Block writers of *table* until the migration ends; readers continue.

    The copy sees only rows committed before it starts. Without this lock a run
    committed between the copy and the ``DROP TABLE`` went with the old table, and
    the migration reported success. Writers that waited then use the new table.
    """
    if not _TABLE_NAME.match(table):
        raise ValueError(f"not a plain table name: {table!r}")
    op.execute(f"LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE")
