"""One check of a capsule reads the log's leaf hashes once, and misses no change for it.

``verify_entry`` and ``compute_root_at_size`` are asked one after the other. The change here
comes between the two, or during one of them.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule

from novafabric._sqlite_snapshot import NoWriteReader
from novafabric.compliance.export._seal_guard import seal_verdict_for_reading
from novafabric.trust.novaseal import merkle
from novafabric.trust.novaseal.merkle import MerkleLog, MerkleTrees, _leaf_hash

SIZE = 7
OTHER_LEAF = _leaf_hash(b"not in the log")


@pytest.fixture
def leaf_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every query for all leaf hashes that a read-only log runs from here on."""
    seen: list[str] = []
    real = NoWriteReader._open

    def note(statement: str) -> None:
        if "leaf_hash" in statement and statement.endswith("FROM leaves ORDER BY leaf_index"):
            seen.append(statement)

    def traced(self: NoWriteReader) -> None:
        real(self)
        self.connection.set_trace_callback(note)

    monkeypatch.setattr(NoWriteReader, "_open", traced)
    return seen


def _log(path: Path, prefix: str = "e") -> Path:
    with closing(MerkleLog(path)) as log:
        for i in range(SIZE):
            log.append({"entry": f"{prefix}{i}"})
    return path


def _sql(path: Path, *statements: str) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        for name in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            conn.execute(f"DROP TRIGGER {name[0]}")
        for statement in statements:
            conn.execute(statement)


def _edit(path: Path) -> None:
    _sql(path, f"UPDATE leaves SET leaf_hash='{OTHER_LEAF}' WHERE leaf_index=1")


def _cut(path: Path) -> None:
    _sql(path, "DELETE FROM leaves WHERE leaf_index>=2")


def _replace(path: Path) -> None:
    _log(path.with_name("other.db"), "other").replace(path)


def _rewrite_bytes(path: Path) -> None:
    """The leaf hash changed in the file itself, with the modification time put back."""
    before, data = path.stat(), path.read_bytes()
    old = _leaf_hash(b'{"entry":"e1"}').encode()
    assert old in data
    with path.open("r+b") as handle:
        handle.write(data.replace(old, OTHER_LEAF.encode()))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


CHANGES: dict[str, Callable[[Path], None]] = {
    "edited": _edit, "cut": _cut, "replaced": _replace, "bytes": _rewrite_bytes,
}  # fmt: skip


def _fresh_root(path: Path) -> str | None:
    with closing(MerkleLog(path, read_only=True)) as log:
        return log.compute_root_at_size(3)


@pytest.mark.parametrize("shared", [False, True], ids=["one capsule", "bulk run"])
@pytest.mark.parametrize(
    ("journal", "change"),
    # A live connection to a log not in WAL mode keeps to the file and pages it opened: the
    # other two changes are seen by the next check.
    [("wal", change) for change in CHANGES] + [("delete", "edited"), ("delete", "cut")],
)
def test_a_change_between_the_two_questions_is_seen(
    tmp_path: Path, journal: str, change: str, shared: bool
) -> None:
    path = _log(tmp_path / "log.db")
    if journal == "delete":  # such a log is read live, with no check afterwards
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
    with closing(MerkleLog(path, read_only=True)) as log:
        log.trees = MerkleTrees() if shared else None
        assert log.verify_entry(2)
        before = log.compute_root_at_size(3)
        assert log.verify_entry(2)
        CHANGES[change](path)
        now = log.compute_root_at_size(3)
        assert now == _fresh_root(path) != before
        assert log.verify_entry(2) is (change == "replaced")


def test_a_log_with_a_pending_wal_is_one_snapshot_for_the_whole_check(tmp_path: Path) -> None:
    """As before: a change is seen by the next check, which opens the log again."""
    path = _log(tmp_path / "log.db")
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("CREATE TABLE pending (x)")
        assert Path(f"{path}-wal").exists()
        with closing(MerkleLog(path, read_only=True)) as log:
            assert log.verify_entry(2)
            before = log.compute_root_at_size(3)
            _edit(path)
            assert log.compute_root_at_size(3) == before
        assert _fresh_root(path) != before


@pytest.mark.parametrize("change", list(CHANGES))
def test_a_change_during_a_question_is_not_remembered_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    path = _log(tmp_path / "log.db")
    real, struck = merkle._compute_inclusion_proof, []

    def overtaken(index: int, leaves: list[str], version: int = 1) -> list[str]:
        if not struck:  # after the leaves were read, before the answer is given
            struck.append(True)
            CHANGES[change](path)
        return real(index, leaves, version)

    monkeypatch.setattr(merkle, "_compute_inclusion_proof", overtaken)
    with closing(MerkleLog(path, read_only=True)) as log:
        assert log.verify_entry(2) is (change == "replaced")
        assert log.compute_root_at_size(3) == _fresh_root(path)
    assert struck


def test_an_open_log_for_writing_remembers_nothing(tmp_path: Path) -> None:
    with closing(MerkleLog(_log(tmp_path / "log.db"))) as log:
        assert log.verify_entry(2)
        log.append({"entry": "later"})
        assert log.verify_entry(SIZE)
        assert log.compute_root_at_size(SIZE + 1) == log.current_root()


@pytest.mark.parametrize("pending", [False, True], ids=["idle log", "pending WAL"])
def test_a_capsule_check_reads_the_leaves_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leaf_reads: list[str], pending: bool
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    seal_home(home, monkeypatch)
    first, second = (sealed_capsule(tmp_path / "runs" / name) for name in "ab")
    path = home / "novaseal-merkle.db"
    with closing(sqlite3.connect(path)) as writer:
        if pending:
            writer.execute("CREATE TABLE pending (x)")
        leaf_reads.clear()
        assert seal_verdict_for_reading(first).coverage == "bound"
        assert len(leaf_reads) == 1
        # The next capsule reads them again, so it finds what happened since.
        assert seal_verdict_for_reading(second).coverage == "bound"
        assert len(leaf_reads) == 2
        _sql(path, f"UPDATE leaves SET leaf_hash='{OTHER_LEAF}' WHERE leaf_index=1")
        assert seal_verdict_for_reading(first).reason == "log_integrity_failed"
