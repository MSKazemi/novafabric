"""A record appended after a torn last line stays a line of its own.

A writer killed mid-record leaves bytes with no newline after them. An appender
that writes straight after those bytes glues its record onto them, and the
readers skip the merged line: the new record is lost.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.kg.crdt import CRDTAccumulator
from novafabric.retention import holds
from novafabric.serve import audit


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv(audit.AUDIT_ENV, str(tmp_path / "dashboard-audit.jsonl"))
    monkeypatch.chdir(tmp_path)


def test_dashboard_audit_record_survives_a_torn_line(tmp_path: Path) -> None:
    log = tmp_path / "dashboard-audit.jsonl"
    log.write_bytes(b'{"audit_id":"to')

    written = audit.append(
        action="x", args={}, cli_equivalent="x", actor_token_fp="f", result="ok"
    )

    assert [r["audit_id"] for r in audit.read_recent()] == [written["audit_id"]]
    assert log.read_bytes().startswith(b'{"audit_id":"to\n')  # the torn bytes stay


def test_hold_placed_after_a_torn_line_is_read_and_releasable() -> None:
    first = holds.place_hold("reg", "one", actor="a")
    with first.source.open("ab") as fh:
        fh.write(b'{"hold_id":"ho')

    second = holds.place_hold("reg", "two", actor="a")

    assert second.hold_id in holds.active_hold_ids("reg")
    assert holds.release_hold(second.hold_id, actor="a") == ["reg"]
    assert second.hold_id not in holds.active_hold_ids("reg")
    assert len(holds.active_hold_ids("reg")) == 2  # the first and the torn (fail closed)


def test_wal_increment_after_a_torn_line_is_replayed(tmp_path: Path) -> None:
    wal = tmp_path / "kg.wal"
    wal.write_bytes(b'{"k":["a')

    CRDTAccumulator(wal_path=wal).accumulate("s", "d", "CALLS", "cap-1")

    replayed = CRDTAccumulator(wal_path=wal).pending()
    assert [(d["src"], d["call_count"]) for d in replayed] == [("s", 1)]
