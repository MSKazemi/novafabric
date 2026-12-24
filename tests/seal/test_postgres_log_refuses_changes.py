"""Postgres refuses TRUNCATE on the seal log, and any change to a stored tree head."""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Iterator

import pytest

from novafabric.trust.novaseal.merkle import LeavesRemovedError, PostgresMerkleLog

pytestmark = pytest.mark.skipif(
    not (os.environ.get("NOVA_INTEGRATION") and os.environ.get("NOVA_TEST_POSTGRES_DSN")),
    reason="Set NOVA_INTEGRATION=1 and NOVA_TEST_POSTGRES_DSN to run",
)

_CHANGES = [
    "TRUNCATE nova_seal_leaves",
    "TRUNCATE nova_seal_tree_heads",
    "TRUNCATE nova_seal_leaves, nova_seal_tree_heads",
    "UPDATE nova_seal_tree_heads SET root_hash = 'forged' WHERE tree_size = 2",
    "DELETE FROM nova_seal_tree_heads WHERE tree_size = 2",
]
_NEW_GUARDS = {
    "reject_leaf_truncate": "nova_seal_leaves",
    "reject_tree_head_update": "nova_seal_tree_heads",
    "reject_tree_head_delete": "nova_seal_tree_heads",
    "reject_tree_head_truncate": "nova_seal_tree_heads",
}


@pytest.fixture()
def dsn() -> Iterator[str]:
    """A schema of its own, so that a log another test left is not touched."""
    import psycopg

    base = os.environ["NOVA_TEST_POSTGRES_DSN"]
    schema = f"guards_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
    yield f"{base}{'&' if '?' in base else '?'}options=-csearch_path%3D{schema}"
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA {schema} CASCADE")


def _log(dsn: str, entries: int = 0) -> None:
    """Open the log, append *entries*, and check it."""
    log = PostgresMerkleLog(dsn)
    for number in range(entries):
        log.append({"number": number})
    result = log.verify_consistency(full=True)
    assert result.consistent, result.errors
    log.close()


def _heads(dsn: str) -> list[tuple[object, ...]]:
    import psycopg

    with psycopg.connect(dsn) as conn:
        return conn.execute("SELECT * FROM nova_seal_tree_heads ORDER BY tree_size").fetchall()


def _drop_new_guards(dsn: str) -> None:
    """Leave the log as an earlier release created it."""
    import psycopg

    with psycopg.connect(dsn) as conn:
        for name, table in _NEW_GUARDS.items():
            conn.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")


@pytest.mark.parametrize("log_of_an_earlier_release", [False, True])
def test_every_change_is_refused_and_appends_go_on(
    dsn: str, log_of_an_earlier_release: bool
) -> None:
    import psycopg

    _log(dsn, entries=3)
    before = _heads(dsn)
    if log_of_an_earlier_release:
        _drop_new_guards(dsn)
        _log(dsn)  # the next start

    for change in _CHANGES:
        with psycopg.connect(dsn) as conn:
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                conn.execute(change)

    assert _heads(dsn) == before
    _log(dsn, entries=1)
    assert len(_heads(dsn)) == 4


def test_a_role_that_does_not_own_the_tables_still_appends(
    dsn: str, caplog: pytest.LogCaptureFixture
) -> None:
    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    _log(dsn, entries=2)
    _drop_new_guards(dsn)
    role = f"sealer_{uuid.uuid4().hex[:12]}"
    fake = "not-a" + "-secret"
    with psycopg.connect(dsn) as conn:
        schema = conn.execute("SELECT current_schema()").fetchone()[0]
        conn.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{fake}'")
        conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
        conn.execute(f"GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA {schema} TO {role}")
    try:
        with caplog.at_level(logging.WARNING):
            _log(make_conninfo(**{**conninfo_to_dict(dsn), "user": role, "password": fake}), 1)
        assert "does not refuse TRUNCATE" in caplog.text
        assert len(_heads(dsn)) == 3
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute(f"DROP OWNED BY {role}")
            conn.execute(f"DROP ROLE {role}")


def test_an_append_does_not_replace_a_stored_head(dsn: str) -> None:
    """The newest leaf is gone and its head is not: the head is the only trace of it."""
    import psycopg

    _log(dsn, entries=3)
    before = _heads(dsn)
    with psycopg.connect(dsn) as conn:  # as the owner can
        conn.execute("ALTER TABLE nova_seal_leaves DISABLE TRIGGER USER")
        conn.execute("DELETE FROM nova_seal_leaves WHERE leaf_index = 2")
        conn.execute("ALTER TABLE nova_seal_leaves ENABLE TRIGGER USER")

    log = PostgresMerkleLog(dsn)
    with pytest.raises(LeavesRemovedError, match="holds 2, .* for 3 .*`nova seal log verify`"):
        log.append({"number": "replacement"})
    log.close()

    assert _heads(dsn) == before
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM nova_seal_leaves").fetchone() == (2,)
