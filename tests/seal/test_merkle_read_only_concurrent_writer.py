"""Verification while another process appends reads one committed state of the log.

Each read may answer with the old root or a newer one; it is never an error and never
an inconsistent log, however the writer connects and checkpoints. The reads cross both
paths: in place when the log is momentarily idle, from a copy when it has a ``-wal``.
"""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from novafabric.trust.novaseal.merkle import MerkleLog

_WRITER = """
import sys
from pathlib import Path

from novafabric.trust.novaseal.merkle import MerkleLog

db, stop, style = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]


def connect():
    log = MerkleLog(db)
    if style == "checkpointing":
        log._conn.execute("PRAGMA wal_autocheckpoint=2")
    return log


log = None if style == "reconnecting" else connect()
print("ready", flush=True)
i = 0
while not stop.exists() and i < 3000:
    writer = log or connect()
    writer.append({"note": "x" * 2000, "i": i})
    if log is None:
        writer.close()  # the last connection: checkpoints and removes the WAL
    i += 1
"""


def _seed(db: Path) -> None:
    log = MerkleLog(db)
    for i in range(100):
        log.append({"note": "s" * 4000, "seed": i})
    log.close()


@contextmanager
def _writing(db: Path, style: str) -> Iterator[None]:
    stop = db.parent / "stop"
    process = subprocess.Popen(
        [sys.executable, "-c", _WRITER, str(db), str(stop), style],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
        yield
    finally:
        stop.touch()
        assert process.wait(timeout=60) == 0, "the writer failed"


@pytest.mark.parametrize("style", ["connected", "checkpointing", "reconnecting"])
def test_verifying_under_a_writer_sees_one_committed_state(tmp_path: Path, style: str) -> None:
    db = tmp_path / "log.db"
    _seed(db)
    seen: list[tuple[int, str | None]] = []

    with _writing(db, style):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and len(seen) < 400:
            log = MerkleLog(db, read_only=True)
            try:
                result = log.verify_consistency()
                assert result.consistent, result.errors
                seen.append((result.leaf_count, result.root_hash))
            finally:
                log.close()

    assert len({size for size, _ in seen}) > 1, "the writer never appended during the reads"
    assert [size for size, _ in seen] == sorted(size for size, _ in seen)
    final = MerkleLog(db, read_only=True)
    try:
        assert all(final.root_at_size(size) == root for size, root in seen)
    finally:
        final.close()
