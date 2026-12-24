"""A write the spool reports as successful is one the forwarder will read.

The Go reader skips a segment whose event line is over ``MaxEventBytes`` and then
acknowledges past it, and it never reads a sequence at or below the checkpoint.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from novafabric.collector_cffi.spool import (
    MAX_EVENT_BYTES,
    EventTooLargeError,
    NovaPySpool,
    _PurePythonSpool,
)


def _segments(spool: Path) -> list[Path]:
    return sorted(spool.glob("*.jsonl"))


def test_an_event_the_forwarder_cannot_read_is_refused(tmp_path: Path) -> None:
    with NovaPySpool(tmp_path) as spool:
        with pytest.raises(EventTooLargeError):
            spool.write(b"x" * (MAX_EVENT_BYTES + 1))
    assert _segments(tmp_path) == []


def test_an_event_at_the_limit_is_written(tmp_path: Path) -> None:
    with NovaPySpool(tmp_path) as spool:
        spool.write(b"x" * MAX_EVENT_BYTES)
    assert len(_segments(tmp_path)) == 1


def test_a_sequence_drained_while_the_writer_held_it_is_not_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_link = os.link
    calls = []

    def link_after_the_drain(src: str, dst: str) -> None:
        if not calls:
            # Between choosing seq 0 and committing it, another writer committed
            # seq 0 and the forwarder published, acknowledged and removed it.
            (tmp_path / "checkpoint.json").write_text(
                json.dumps({"last_ack_seq": 0, "last_ack_offset": 0, "initialized": True})
            )
        calls.append(dst)
        real_link(src, dst)

    monkeypatch.setattr(os, "link", link_after_the_drain)
    _PurePythonSpool(tmp_path).write(b'{"i": 1}')

    (segment,) = _segments(tmp_path)
    assert segment.name == f"{1:020d}.jsonl"  # above the checkpoint: it will be read
    assert int.from_bytes(segment.read_bytes()[4:12], "little") == 1


def test_the_write_limit_leaves_room_for_the_publish_headers(tmp_path: Path) -> None:
    with NovaPySpool(tmp_path) as spool:
        with pytest.raises(EventTooLargeError):
            spool.write(b"x" * (1 << 20))
    assert _segments(tmp_path) == []
