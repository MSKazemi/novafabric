"""``ensure_private_file`` refuses a planted FIFO instead of hanging on it.

It opened the path ``O_RDONLY | O_CREAT`` without ``O_NONBLOCK``. Opening a FIFO
for reading blocks until some process opens it for writing, so a FIFO planted
where the serve audit log or a PII ``dek.db`` belongs hung the caller forever,
and the "not a regular file" check after the open was never reached.
"""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path

import pytest

from novafabric._safe_path import PathEscapeError, ensure_private_file

pytestmark = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")


def _release_reader(fifo: Path) -> None:
    """Unblock a reader stuck in open(), so a regression fails instead of leaking a thread."""
    try:
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        return  # no reader is waiting
    os.close(fd)


def test_a_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "audit.jsonl"
    os.mkfifo(fifo, 0o600)
    outcome: list[BaseException | None] = []

    def call() -> None:
        try:
            ensure_private_file(fifo)
        except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
            outcome.append(exc)
        else:
            outcome.append(None)

    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    worker.join(timeout=10)
    if worker.is_alive():
        _release_reader(fifo)
        worker.join(timeout=10)
        pytest.fail("ensure_private_file blocked on a FIFO")
    assert len(outcome) == 1
    assert isinstance(outcome[0], PathEscapeError), outcome
    assert "not a regular file" in str(outcome[0])
    assert stat.S_ISFIFO(os.lstat(fifo).st_mode), "the FIFO must be left as it was"


def test_a_regular_file_is_still_created_private(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "dek.db"
    assert ensure_private_file(target) == target
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600
    assert target.read_bytes() == b""


def test_an_existing_file_keeps_its_bytes_and_is_narrowed(tmp_path: Path) -> None:
    target = tmp_path / "audit.jsonl"
    target.write_bytes(b'{"a": 1}\n')
    target.chmod(0o644)
    ensure_private_file(target)
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600
    assert target.read_bytes() == b'{"a": 1}\n'
