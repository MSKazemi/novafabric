"""A torn line: later records stay on their own line, and the damage is still named."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path

import pytest

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence.bundle import EvidenceBundleBuilder, _read_receipt_lines, seal_notes_of
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.replay import _engine
from novafabric.replay._child_observer import EventLog
from novafabric.replay._contract import read_events
from novafabric.replay._event_log_integrity import missing_events
from novafabric.storage import _migration

TORN = b'{"event":"model_li'


def test_event_writer_keeps_its_line_and_the_torn_one_is_reported(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    log.write_bytes(TORN)
    EventLog(log).emit("model_live")
    events = read_events(log)
    assert [e for e in events if e["event"] == "model_live"]
    assert missing_events(events) == 1


def test_whole_event_log_reports_nothing(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    writer = EventLog(log)
    writer.emit("model_live")
    writer.emit("model_live")
    assert b"\n\n" not in log.read_bytes()
    assert missing_events(read_events(log)) == 0


def test_install_failure_line_is_not_glued_to_a_torn_one(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    log.write_bytes(TORN)
    # An empty novafabric package makes the dispatcher import fail in the child.
    (tmp_path / "novafabric").mkdir()
    (tmp_path / "novafabric" / "__init__.py").write_text("")
    loader = tmp_path / "loader.py"
    loader.write_text(textwrap.dedent(_engine._MOCK_HOOK_LOADER))
    subprocess.run(  # noqa: S603
        [sys.executable, str(loader)],
        env={
            "PYTHONPATH": str(tmp_path),
            "NOVAFABRIC_REPLAY_QUEUE_PATH": "x",
            "NOVAFABRIC_REPLAY_EVENTS_PATH": str(log),
        },
        capture_output=True,
        check=False,
    )
    assert json.loads(log.read_bytes().splitlines()[1])["event"] == "install_failed"


def test_migration_log_record_is_not_glued(tmp_path: Path) -> None:
    log = tmp_path / "migration.jsonl"
    log.write_bytes(b'{"table":"ru')
    result = _migration.TableMigrationResult(table="runs", rows_read=1, rows_written=1, status="ok")
    _migration._write_log(_migration.MigrationSummary(dry_run=False, table_results=[result]), log)
    assert json.loads(log.read_bytes().splitlines()[1])["table"] == "runs"


def test_bad_energy_lines_are_counted_and_noted() -> None:
    receipts, unreadable = _read_receipt_lines(b'{"a":1}\n{"a\n\xff\n[1]\n\n{"b":2}\n')
    assert (len(receipts), unreadable) == (2, 3)
    assert _read_receipt_lines(b'{"a":1}\n')[1] == 0
    notes = seal_notes_of({"run_id": "r", "energy_receipts_unreadable_lines": unreadable})
    assert "3 line(s) are not a readable receipt" in notes[0]
    assert seal_notes_of({"run_id": "r"}) == []


def test_evidence_export_names_a_torn_energy_line(tmp_path: Path) -> None:
    capsule = (
        CaptureOrchestrator(base_dir=tmp_path / "runs")
        .run(command=[sys.executable, "-c", "pass"])
        .capsule_dir
    )
    (capsule / "energy-receipts.jsonl").write_bytes(b'{"measurement_source":"rapl"}\n{"meas')
    private, _ = generate_keypair(tmp_path / "keys")
    out = tmp_path / "e.zip"
    builder = EvidenceBundleBuilder(capsule, LocalSigner(private), out)
    builder.build()
    assert any("1 line(s) are not a readable receipt" in n for n in builder.seal_notes)
    with zipfile.ZipFile(out) as zf:
        member = next(n for n in zf.namelist() if n.endswith("energy.intoto.json"))
        payload = json.loads(base64.b64decode(json.loads(zf.read(member))["payload"]))
    assert payload["predicate"]["receipts_total"] == 1


def test_lineage_jsonl_reads_past_a_bad_line(tmp_path: Path) -> None:
    pytest.importorskip("pyarrow")
    from novafabric.lineage.migration.parquet_replay import edges_from_jsonl

    path = tmp_path / "edges.jsonl"
    path.write_bytes(b'{"edge_id":"a"}\n{"edge_\n\xff\n[1]\n{"source":1}\n{"edge_id":"b"}\n')
    bad: list[int] = []
    assert edges_from_jsonl(path, bad_lines=bad).column("edge_id").to_pylist() == ["a", "b"]
    assert bad == [2, 3, 4, 5]
