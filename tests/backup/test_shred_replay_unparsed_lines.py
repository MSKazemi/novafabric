"""The crypto-shred replay chain-checks every decision log that exists.

Each log is read line by line (a line that is not UTF-8, not JSON or not a JSON
object never raises) and its hash chain is verified whether or not any shred or
erasure record was found in it (A76).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup.restore import _replay_crypto_shreds


def _chained_log(path: Path, entries: int = 1) -> Path:
    log = AuditLog(path)
    for i in range(entries):
        log.append(
            event_type=AuditEventType.HOLD_CREATE,
            actor="ops",
            resource_id=f"hold-{i}",
            details={"reason": "unrelated entry"},
        )
    return path


def _append(path: Path, raw: bytes) -> None:
    with path.open("ab") as fh:
        fh.write(raw + b"\n")


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def test_a_clean_log_without_shreds_still_passes(tmp_path: Path, home: Path) -> None:
    log = _chained_log(tmp_path / "audit.jsonl", entries=3)

    step = _replay_crypto_shreds(home, [log])

    assert step.ok is True, step.detail
    assert "no applied crypto-shred records" in step.detail


def test_a_missing_log_is_still_nothing_to_replay(tmp_path: Path, home: Path) -> None:
    step = _replay_crypto_shreds(home, [tmp_path / "absent.jsonl"])

    assert step.ok is True
    assert "nothing to replay" in step.detail


def test_a_record_removed_from_the_middle_fails_the_step(tmp_path: Path, home: Path) -> None:
    log = _chained_log(tmp_path / "audit.jsonl", entries=3)
    lines = log.read_bytes().splitlines(keepends=True)
    log.write_bytes(lines[0] + lines[2])  # every remaining line still parses

    step = _replay_crypto_shreds(home, [log])

    assert step.ok is False
    assert "chain" in step.detail
    assert "no applied crypto-shred records" not in step.detail


def test_an_unchained_line_fails_the_step(tmp_path: Path, home: Path) -> None:
    log = _chained_log(tmp_path / "audit.jsonl")
    _append(log, b'{"event_type": "other"}')  # parses, but was never chained

    step = _replay_crypto_shreds(home, [log])

    assert step.ok is False
    assert "chain" in step.detail


def test_a_damaged_shred_line_fails_the_step(tmp_path: Path, home: Path) -> None:
    log = _chained_log(tmp_path / "audit.jsonl")
    # A shred record cut off mid-write: not JSON, so no reader sees it.
    _append(log, b'{"event_type": "retention.action", "details": {"action": "crypto-sh')

    step = _replay_crypto_shreds(home, [log])

    assert step.ok is False
    assert "chain" in step.detail
    assert "no applied crypto-shred records" not in step.detail


def test_a_non_utf8_line_fails_the_step_without_raising(tmp_path: Path, home: Path) -> None:
    log = _chained_log(tmp_path / "audit.jsonl")
    _append(log, b'{"event_type": "retention.action", "note": "caf\xe9"}')

    step = _replay_crypto_shreds(home, [log])

    assert step.ok is False
    assert "chain" in step.detail


def test_a_json_array_line_fails_the_step_without_raising(tmp_path: Path, home: Path) -> None:
    log = _chained_log(tmp_path / "audit.jsonl")
    _append(log, b"[1, 2]")

    step = _replay_crypto_shreds(home, [log])

    assert step.ok is False
    assert "chain" in step.detail


def test_a_damaged_moved_aside_log_fails_even_when_the_restored_one_is_clean(
    tmp_path: Path, home: Path
) -> None:
    restored = _chained_log(tmp_path / "restored.jsonl")
    aside = _chained_log(tmp_path / "aside.jsonl")
    _append(aside, b"{not json")

    step = _replay_crypto_shreds(home, [restored, aside])

    assert step.ok is False
    assert str(aside) in step.detail
    assert str(restored) not in step.detail
