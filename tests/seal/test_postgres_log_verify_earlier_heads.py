"""``PostgresMerkleLog.verify_consistency`` compares every stored head (no server needed)."""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.trust.novaseal.merkle import (
    ROOT_VERSION_V2,
    ConsistencyResult,
    PostgresMerkleLog,
    _leaf_hash,
    compute_root,
)


class _Cursor:
    """Answers the SELECTs of ``verify_consistency`` from in-memory rows."""

    def __init__(self, leaves: list[tuple[int, str, str]], heads: dict[int, str]) -> None:
        self._leaves, self._heads = leaves, heads
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = ()) -> None:
        if "MAX(tree_size)" in sql:
            self._rows = [(max(self._heads, default=None),)]
        elif "root_version, 1" in sql:
            self._rows = [(0,)]
        elif "tree_size, root_hash" in sql:
            self._rows = list(self._heads.items())
        elif "tree_size = %s" in sql:
            self._rows = [(self._heads[params[0]],)] if params[0] in self._heads else []
        elif "COUNT(*) FROM nova_seal_leaves" in sql:
            self._rows = [(len(self._leaves),)]
        elif "IN (" in sql:
            self._rows = [row for row in self._leaves if row[0] in params]
        elif sql.startswith("SELECT leaf_index FROM"):
            self._rows = [(row[0],) for row in self._leaves]
        elif sql.startswith("SELECT leaf_hash FROM"):
            self._rows = [(row[1],) for row in self._leaves]
        else:
            raise AssertionError(f"unexpected query: {sql}")

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _Conn:
    def __init__(self, leaves: list[tuple[int, str, str]], heads: dict[int, str]) -> None:
        self.leaves, self.heads = leaves, heads

    def cursor(self) -> _Cursor:
        return _Cursor(self.leaves, self.heads)


def _row(index: int, body: str) -> tuple[int, str, str]:
    return index, _leaf_hash(body.encode()), body


def _conn(n: int = 5) -> _Conn:
    leaves = [_row(i, f'{{"index":{i}}}') for i in range(n)]
    hashes = [row[1] for row in leaves]
    return _Conn(leaves, {k: compute_root(hashes[:k], root_version=2) for k in range(1, n + 1)})


def _verify(conn: _Conn) -> ConsistencyResult:
    log = PostgresMerkleLog("postgresql://unused/unused")
    log._conn = conn
    log._resolved_root_version = ROOT_VERSION_V2
    return log.verify_consistency(full=True)


def test_untouched_log_is_consistent() -> None:
    result = _verify(_conn())
    assert result.consistent, result.errors


def test_rewritten_entry_with_only_the_newest_head_updated_is_reported() -> None:
    conn = _conn()
    conn.leaves[1] = _row(1, '{"index":"forged"}')
    conn.heads[5] = compute_root([row[1] for row in conn.leaves], root_version=2)

    result = _verify(conn)
    assert not result.consistent
    assert any("root mismatch at size 2" in e for e in result.errors)
    assert any("v0.107.0 or earlier" in e for e in result.errors)


@pytest.mark.parametrize("size", [1, 4])
def test_deleted_earlier_head_is_reported(size: int) -> None:
    conn = _conn()
    del conn.heads[size]

    result = _verify(conn)
    assert not result.consistent
    assert any(f"no tree_head found for size {size}" in e for e in result.errors)
