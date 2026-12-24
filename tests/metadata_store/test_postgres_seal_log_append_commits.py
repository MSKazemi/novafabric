"""An append to the Postgres seal log is committed, whatever was read before it.

A read leaves psycopg's implicit transaction open. The append then ran as a savepoint
inside it: it returned the leaf as logged, and the leaf was gone after ``close()``.
"""

from __future__ import annotations

import psycopg

from novafabric.trust.novaseal.merkle import _PG_APPEND_LOCK_KEY, PostgresMerkleLog


def test_pg_append_after_a_read_is_committed(postgres_url: str) -> None:
    log = PostgresMerkleLog(postgres_url)
    first = log.append({"capsule_id": "one"})
    size = log.tree_size()  # opens the implicit transaction

    second = log.append({"capsule_id": "two"})

    # Another session sees it, and is not kept waiting on the append lock.
    with psycopg.connect(postgres_url) as conn:
        assert conn.execute(
            "SELECT leaf_hash FROM nova_seal_leaves WHERE leaf_index = %s",
            (second["leaf_index"],),
        ).fetchone() == (second["leaf_hash"],)
        assert conn.execute(
            "SELECT pg_try_advisory_xact_lock(%s)", (_PG_APPEND_LOCK_KEY,)
        ).fetchone() == (True,)
    log.close()

    reopened = PostgresMerkleLog(postgres_url)
    try:
        assert reopened.tree_size() == size + 1
        assert reopened.get_leaf_hash(first["leaf_index"]) == first["leaf_hash"]  # type: ignore[arg-type]
        assert reopened.verify_consistency().consistent
    finally:
        reopened.close()
