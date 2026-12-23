"""``verify_consistency`` compares every stored tree head with the leaves, not only the newest."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.trust.novaseal.merkle import (
    ROOT_VERSION_V1,
    ROOT_VERSION_V2,
    ConsistencyResult,
    MerkleLog,
    _leaf_hash,
    _prefix_roots,
    compute_root,
)


def _log(path: Path, n: int = 5, root_version: int = ROOT_VERSION_V2) -> Path:
    log = MerkleLog(path, root_version=root_version)
    for i in range(n):
        log.append({"index": i})
    log.close()
    return path


def _verify(path: Path) -> ConsistencyResult:
    log = MerkleLog(path, read_only=True)
    try:
        return log.verify_consistency()
    finally:
        log.close()


@pytest.mark.parametrize("version", [ROOT_VERSION_V1, ROOT_VERSION_V2])
def test_prefix_roots_match_compute_root_at_every_size(version: int) -> None:
    leaves = [_leaf_hash(str(i).encode()) for i in range(33)]
    assert list(_prefix_roots(leaves, version)) == [
        compute_root(leaves[:k], root_version=version) for k in range(1, 34)
    ]


@pytest.mark.parametrize("version", [ROOT_VERSION_V1, ROOT_VERSION_V2])
def test_untouched_log_is_consistent(tmp_path: Path, version: int) -> None:
    result = _verify(_log(tmp_path / "m.db", n=9, root_version=version))
    assert result.consistent, result.errors


@pytest.mark.parametrize("version", [ROOT_VERSION_V1, ROOT_VERSION_V2])
def test_rewritten_entry_with_only_the_newest_head_updated_is_reported(
    tmp_path: Path, version: int
) -> None:
    path = _log(tmp_path / "m.db", root_version=version)
    body = '{"index":"forged"}'
    raw = sqlite3.connect(path)
    raw.execute("DROP TRIGGER reject_leaf_update")
    raw.execute(
        "UPDATE leaves SET entry_json = ?, leaf_hash = ? WHERE leaf_index = 1",
        (body, _leaf_hash(body.encode())),
    )
    hashes = [r[0] for r in raw.execute("SELECT leaf_hash FROM leaves ORDER BY leaf_index")]
    raw.execute(
        "UPDATE tree_heads SET root_hash = ? WHERE tree_size = 5",
        (compute_root(hashes, root_version=version),),
    )
    raw.commit()
    raw.close()

    result = _verify(path)
    assert not result.consistent
    assert any("root mismatch at size 2" in e for e in result.errors)


def test_deleted_earlier_head_is_reported(tmp_path: Path) -> None:
    path = _log(tmp_path / "m.db")
    raw = sqlite3.connect(path)
    raw.execute("DELETE FROM tree_heads WHERE tree_size < 5")
    raw.commit()
    raw.close()

    result = _verify(path)
    assert not result.consistent
    assert any("no tree_head found for size 1" in e for e in result.errors)
