"""A reader of a log without a hash chain says which lines it could not read.

Nothing else reports such a line of the dashboard log: it has no chain to break.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._paths import dashboard_audit_path
from novafabric.cli.main import app

GOOD = {"ts": "2026-12-24T10:00:00+00:00", "action": "register_asset", "result": "ok"}
UNREADABLE = pytest.mark.parametrize(
    "line",
    [b"{broken", b"[" * 100_000, b"9" * 5_000, b"[1, 2]", b"\xff\xfe"],
    ids=["broken", "deep", "huge-number", "list", "not-utf8"],
)


def _write(path: Path, *lines: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(line + b"\n" for line in lines))


def _export(*args: str) -> tuple[int, str, list[str]]:
    done = CliRunner().invoke(app, ["audit-log", "export", "--source", *args])
    return done.exit_code, " ".join(done.stderr.split()), done.stdout.splitlines()


@UNREADABLE
def test_the_dashboard_export_counts_and_names_the_lines_it_left_out(line: bytes) -> None:
    good = json.dumps(GOOD).encode()
    _write(dashboard_audit_path(), good, line, b"", good, line)

    code, said, out = _export("dashboard")

    assert code == 0
    assert len(out) == 3  # the header and the two readable entries
    assert "exported 2 entries" in said
    assert "2 line(s) could not be read and are not in the export: line(s) 2, 5" in said


def test_a_long_list_of_lines_is_cut_but_the_count_is_exact() -> None:
    _write(dashboard_audit_path(), *[b"{broken"] * 25)

    _, said, _ = _export("dashboard")

    assert "25 line(s) could not be read" in said
    assert said.endswith("line(s) 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, …")


def test_a_readable_dashboard_log_has_no_such_note() -> None:
    _write(dashboard_audit_path(), json.dumps(GOOD).encode(), b"")

    code, said, _ = _export("dashboard")

    assert code == 0
    assert "could not be read" not in said


@UNREADABLE
def test_the_dashboard_audit_reader_goes_on_past_the_line(
    line: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("fastapi")
    from novafabric.serve.audit import read_recent

    good = json.dumps(GOOD).encode()
    _write(dashboard_audit_path(), good, line, good)

    with caplog.at_level(logging.WARNING):
        assert read_recent() == [GOOD, GOOD]
    assert f"unreadable line at byte {len(good) + 1}" in caplog.text


@UNREADABLE
def test_the_alerts_reader_goes_on_past_the_line(
    line: bytes, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("fastapi")
    from novafabric.serve.routers.alerts import emitted_rows

    event = json.dumps({"type": "ops.disk", "event_id": "e1", "occurred_at": "t"}).encode()
    log = tmp_path / "events.jsonl"
    _write(log, event, line)

    with caplog.at_level(logging.WARNING):
        assert [row["id"] for row in emitted_rows(log, set(), 10)] == ["e1"]
    assert f"unreadable line at byte {len(event) + 1}" in caplog.text
