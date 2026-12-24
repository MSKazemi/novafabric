"""A bulk run builds each log's Merkle tree once, and still finds every change to the log.

The kept tree is used only while the log's leaves are the ones it was built from, so each
check here changes the log between two capsules of one run.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export._seal_guard import seal_verdict_for_reading
from novafabric.trust.novaseal import merkle
from novafabric.trust.novaseal.merkle import (
    MerkleLog,
    MerkleTrees,
    UnreadableLeafError,
    _compute_inclusion_proof,
    _leaf_hash,
    _path_in_layers,
    _root_in_layers,
    compute_root,
    merkle_layers,
)
from novafabric.trust.novaseal.removed_seal import ConfiguredLog

VERSIONS = [1, 2]
SIZE = 7


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The leaf count of every whole tree built from here on."""
    seen: list[int] = []
    layers, root = merkle.merkle_layers, merkle.compute_root
    path = merkle._compute_inclusion_proof

    def counting_layers(leaves: list[str], **kw: int) -> list[list[str]]:
        seen.append(len(leaves))
        return layers(leaves, **kw)

    def counting_root(leaves: list[str], **kw: int) -> str:
        seen.append(len(leaves))
        return root(leaves, **kw)

    def counting_path(index: int, leaves: list[str], version: int = 1) -> list[str]:
        seen.append(len(leaves))
        return path(index, leaves, version)

    monkeypatch.setattr(merkle, "merkle_layers", counting_layers)
    monkeypatch.setattr(merkle, "compute_root", counting_root)
    monkeypatch.setattr(merkle, "_compute_inclusion_proof", counting_path)
    return seen


@pytest.mark.parametrize("version", VERSIONS)
def test_a_kept_tree_gives_the_paths_and_roots_a_new_one_gives(version: int) -> None:
    for size in range(1, 34):
        leaves = [_leaf_hash(b"%d" % i) for i in range(size)]
        layers = merkle_layers(leaves, root_version=version)
        for index in range(size):
            assert _path_in_layers(index, layers, version) == _compute_inclusion_proof(
                index, leaves, version
            )
        for first in range(size + 1):
            for asked in VERSIONS:  # a record may name another version than its log
                assert _root_in_layers(first, layers, asked) == compute_root(
                    leaves[:first], root_version=asked
                )


def _log(path: Path, version: int, size: int = SIZE, prefix: str = "e") -> Path:
    with closing(MerkleLog(path, root_version=version)) as log:
        for i in range(size):
            log.append({"entry": f"{prefix}{i}"})
    return path


def _checks(path: Path, trees: MerkleTrees | None, index: int, size: int) -> tuple[bool, object]:
    with closing(MerkleLog(path, read_only=True)) as log:
        log.trees = trees
        return log.verify_entry(index), log.compute_root_at_size(size)


def _sql(path: Path, *statements: str) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        for name in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            conn.execute(f"DROP TRIGGER {name[0]}")
        for statement in statements:
            conn.execute(statement)


def _append(path: Path, version: int) -> None:
    with closing(MerkleLog(path)) as log:
        log.append({"entry": "later"})


def _replace(path: Path, version: int) -> None:
    other = _log(path.with_name("other.db"), version, prefix="other")
    # The stored head of the first log over the leaves of another.
    with closing(sqlite3.connect(path)) as conn:
        head = conn.execute("SELECT MAX(tree_size), root_hash FROM tree_heads").fetchone()
    _sql(other, f"UPDATE tree_heads SET root_hash='{head[1]}' WHERE tree_size={head[0]}")
    other.replace(path)


OTHER_LEAF = _leaf_hash(b"not in the log")
CHANGES: dict[str, tuple[Callable[[Path, int], None], bool]] = {
    "another leaf changed": (
        lambda p, _: _sql(p, f"UPDATE leaves SET leaf_hash='{OTHER_LEAF}' WHERE leaf_index=6"),
        False,
    ),
    "last leaf cut off": (lambda p, _: _sql(p, "DELETE FROM leaves WHERE leaf_index=6"), False),
    "own leaf cut off": (lambda p, _: _sql(p, "DELETE FROM leaves WHERE leaf_index>=2"), False),
    "newest root changed": (
        lambda p, _: _sql(
            p, f"UPDATE tree_heads SET root_hash='{OTHER_LEAF}' WHERE tree_size={SIZE}"
        ),
        False,
    ),
    "heads removed": (lambda p, _: _sql(p, "DELETE FROM tree_heads"), False),
    "other leaves under the old root": (_replace, False),
    "one entry appended": (_append, True),
}


@pytest.mark.parametrize(
    ("change", "pending"),
    [(c, w) for c in CHANGES for w in (False, True) if not (w and CHANGES[c][0] is _replace)],
)
@pytest.mark.parametrize("version", VERSIONS)
def test_a_log_that_changes_during_the_run_is_judged_as_it_is_now(
    tmp_path: Path, version: int, change: str, pending: bool
) -> None:
    path = _log(tmp_path / "log.db", version)
    trees = MerkleTrees()
    assert _checks(path, trees, 2, 3)[0] is True
    act, sound = CHANGES[change]

    with closing(sqlite3.connect(path)) as writer:
        if pending:  # another open connection keeps the WAL there
            writer.execute("SELECT COUNT(*) FROM leaves").fetchone()
        act(path, version)
        assert Path(f"{path}-wal").exists() is pending
        now = _checks(path, trees, 2, 3)
        assert now == _checks(path, None, 2, 3)
        assert now[0] is sound


@pytest.mark.parametrize("version", VERSIONS)
def test_an_open_log_that_changes_is_judged_as_it_is_now(tmp_path: Path, version: int) -> None:
    path = _log(tmp_path / "log.db", version)
    with closing(MerkleLog(path, read_only=True)) as log:
        log.trees = MerkleTrees()
        assert log.verify_entry(2)
        _append(path, version)
        assert log.verify_entry(2) and log.verify_entry(SIZE)
        _sql(path, f"UPDATE leaves SET leaf_hash='{OTHER_LEAF}' WHERE leaf_index=5")
        assert not log.verify_entry(2)


def test_a_leaf_that_becomes_unreadable_is_still_said(tmp_path: Path) -> None:
    path = _log(tmp_path / "log.db", 2)
    trees = MerkleTrees()
    assert _checks(path, trees, 2, 3)[0]
    _sql(path, "UPDATE leaves SET leaf_hash='zz' WHERE leaf_index=5")
    with pytest.raises(UnreadableLeafError):
        _checks(path, trees, 2, 3)


def test_two_logs_of_one_run_keep_a_tree_each(tmp_path: Path, built: list[int]) -> None:
    first = _log(tmp_path / "a.db", 1, 5)
    second = _log(tmp_path / "b.db", 2, 6)
    trees = MerkleTrees()
    built.clear()
    for index in range(5):
        assert _checks(first, trees, index, 3) == (True, _checks(first, None, index, 3)[1])
        assert _checks(second, trees, index, 3)[0]
    assert (built.count(6), len(trees)) == (1, 2)


class Bulk:
    """A host with four sealed capsules, the last with one entry more after it."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = tmp_path / "home"
        self.home.mkdir()
        for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH"):
            monkeypatch.delenv(name, raising=False)
        seal_home(self.home, monkeypatch)
        self.log = self.home / "novaseal-merkle.db"
        self.runs = tmp_path / "runs"
        self.capsules = [sealed_capsule(self.runs / f"c{i}") for i in range(4)]


@pytest.fixture
def bulk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bulk:
    return Bulk(tmp_path, monkeypatch)


def test_many_capsules_share_one_tree(bulk: Bulk, built: list[int]) -> None:
    run = ConfiguredLog()
    verdicts = [seal_verdict_for_reading(c, run_log=run) for c in bulk.capsules]
    assert [v.coverage for v in verdicts] == ["bound"] * 4
    assert built == [4]
    # Without a run's log nothing is kept between two capsules.
    assert seal_verdict_for_reading(bulk.capsules[0]).coverage == "bound"
    assert seal_verdict_for_reading(bulk.capsules[0]).coverage == "bound"
    assert built.count(4) == 3


@pytest.mark.parametrize(
    "change",
    [
        f"UPDATE leaves SET leaf_hash='{OTHER_LEAF}' WHERE leaf_index=3",
        "DELETE FROM leaves WHERE leaf_index=3",
    ],
    ids=["leaf changed", "log cut off"],
)
def test_a_log_changed_between_two_capsules_of_a_run_is_found(bulk: Bulk, change: str) -> None:
    run = ConfiguredLog()
    first, second = bulk.capsules[:2]
    assert seal_verdict_for_reading(first, run_log=run).coverage == "bound"
    _sql(bulk.log, change)
    for shared in (run, None):
        found = seal_verdict_for_reading(second, run_log=shared)
        assert (found.coverage, found.reason) == ("invalid", "log_integrity_failed")


@pytest.mark.parametrize("command", ["lineage", "kg"])
def test_a_bulk_command_builds_one_tree(
    bulk: Bulk, tmp_path: Path, built: list[int], command: str
) -> None:
    if command == "kg":
        pytest.importorskip("kuzu")
    args = {
        "lineage": ["lineage", "import", str(bulk.runs)],
        "kg": ["kg", "ingest", "--all", "--capsule-dir", str(bulk.runs),
               "--path", str(tmp_path / "kg")],
    }[command]  # fmt: skip
    done = CliRunner().invoke(app, args)
    assert done.exit_code == 0, done.output
    assert "seal" not in done.stderr
    assert built == [4]
