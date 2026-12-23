"""The spool writers' own byte bound (``NOVAFABRIC_SPOOL_MAX_MB``).

Planted segments are sparse files, so a full 16 MiB spool costs no disk.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.collector_cffi import spool as spool_mod
from novafabric.collector_cffi.spool import NovaPySpool, SpoolBytesFullError

_BOUND = 16 * 1024 * 1024


def _plant(directory: Path) -> Path:
    path = directory / f"{0:020d}.jsonl"
    with open(path, "wb") as fh:
        fh.truncate(_BOUND - 10)
    return path


@pytest.fixture(autouse=True)
def _pure_python_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spool_mod, "_find_libnovaspool", lambda: None)
    monkeypatch.delenv(spool_mod.SPOOL_MAX_MB_ENV, raising=False)


def test_a_full_spool_refuses_and_counts(tmp_path: Path) -> None:
    kept = _plant(tmp_path)
    writer = NovaPySpool(tmp_path, max_mb=16)
    with pytest.raises(SpoolBytesFullError, match=spool_mod.SPOOL_MAX_MB_ENV):
        writer.write(b'{"a":1}')
    assert writer.refused == 1
    assert kept.exists()
    assert [p.name for p in tmp_path.glob("*.jsonl")] == [kept.name]


def test_an_acknowledged_segment_makes_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _plant(tmp_path)
    (tmp_path / "checkpoint.json").write_text(json.dumps({"last_ack_seq": 0}))
    monkeypatch.setenv(spool_mod.SPOOL_MAX_MB_ENV, "16")
    writer = NovaPySpool(tmp_path)
    writer.write(b'{"a":1}')
    assert writer.refused == 0
    assert not old.exists()
    assert len(list(tmp_path.glob("*.jsonl"))) == 1
