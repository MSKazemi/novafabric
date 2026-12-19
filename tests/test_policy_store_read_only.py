"""A promotion-policy store opened for verification writes nothing.

The policy table shares the Merkle log's database, so opening it read-write while
verifying changed the log.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.promote.exceptions import PolicyNotFoundError
from novafabric.promote.policy_store import PolicyStore
from novafabric.trust.novaseal.merkle import MerkleLog


def _tree(root: Path) -> dict[str, tuple[int, bytes]]:
    return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in sorted(root.iterdir())}


def test_a_missing_database_is_not_created(tmp_path: Path) -> None:
    store = PolicyStore(tmp_path / "absent" / "merkle.db", read_only=True)

    with pytest.raises(PolicyNotFoundError):
        store.get_latest()
    store.close()
    assert not (tmp_path / "absent").exists()


def test_a_log_without_the_policy_table_is_left_as_it_was(tmp_path: Path) -> None:
    log = MerkleLog(tmp_path / "merkle.db")
    log.append({"note": "leaf"})
    log.close()
    before = _tree(tmp_path)

    store = PolicyStore(tmp_path / "merkle.db", read_only=True)
    with pytest.raises(PolicyNotFoundError):
        store.get_latest()
    store.close()

    assert _tree(tmp_path) == before


def test_a_policy_still_in_the_wal_is_read_without_writing(tmp_path: Path) -> None:
    writer = PolicyStore(tmp_path / "merkle.db")
    version = writer.put("signed policy")
    before = _tree(tmp_path)

    store = PolicyStore(tmp_path / "merkle.db", read_only=True)

    assert store.get_latest() == "signed policy"
    assert store.get_by_version(version) == "signed policy"
    store.close()
    assert _tree(tmp_path) == before
    writer.close()
