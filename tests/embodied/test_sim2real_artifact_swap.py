"""``digest_artifact_file`` checks the file it opened, not the one it stat'ed (NF-304).

The regular-file check ran on ``path.stat()`` and the hash on a later ``path.open()``. A
path swapped for a FIFO between the two passed the check, and a blocking open of a FIFO
with no writer waits forever: ``nova embodied sim2real verify --policy`` hung. The file is
now opened non-blocking and ``fstat``-checked on the open descriptor.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

import novafabric.embodied.sim2real as mod
from novafabric.embodied import ArtifactReadError, digest_artifact_file, digest_stream

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")


@needs_fifo
@pytest.mark.timeout(30)
def test_a_fifo_swapped_in_after_the_stat_is_refused_not_waited_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    regular = tmp_path / "policy.ckpt"
    regular.write_bytes(b"weights")
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    real_stat = Path.stat

    # The stat sees a regular file; the open then reaches the FIFO — the race, made exact.
    def stat_as_regular(self: Path, **kw: Any) -> os.stat_result:
        return real_stat(regular if self == fifo else self, **kw)

    monkeypatch.setattr(Path, "stat", stat_as_regular)

    with pytest.raises(ArtifactReadError, match="not a regular file"):
        digest_artifact_file(fifo)


def test_a_regular_file_still_hashes(tmp_path: Path) -> None:
    path = tmp_path / "policy.ckpt"
    path.write_bytes(b"weights")

    assert digest_artifact_file(path) == digest_stream(b"weights")


def test_an_empty_regular_file_hashes(tmp_path: Path) -> None:
    path = tmp_path / "empty"
    path.write_bytes(b"")

    assert digest_artifact_file(path) == digest_stream(b"")


def test_the_opener_adds_nonblocking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []
    real_open = os.open

    def spy(path: Any, flags: int, *a: Any) -> int:
        seen.append(flags)
        return real_open(path, flags, *a)

    monkeypatch.setattr(mod.os, "open", spy)
    path = tmp_path / "f"
    path.write_bytes(b"x")

    digest_artifact_file(path)

    assert seen, "the artifact must be opened through the non-blocking opener"
    assert all(flags & getattr(os, "O_NONBLOCK", 0) for flags in seen)
