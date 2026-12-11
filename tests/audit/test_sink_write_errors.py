"""A sink that fails while writing is a SinkError, and `nova audit-log tail` exits 2.

A full disk (``ENOSPC``) under ``--out`` and a syslog daemon that went away
(``ECONNREFUSED`` on the next UDP send) raised ``OSError`` out of the follow
loop, and the command ended in a traceback. Close after such a failure must not
replace the report with a second traceback.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.audit.sinks import RotatingFileSink, SinkError, SyslogSink
from novafabric.cli.main import app

runner = CliRunner()


class _FullDisk:
    """A text file whose writes and flushes fail with ENOSPC."""

    closed = False

    def write(self, text: str) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    def flush(self) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    def fileno(self) -> int:
        return -1

    def close(self) -> None:
        self.closed = True
        raise OSError(errno.ENOSPC, "No space left on device")


class _RefusingSocket:
    def sendall(self, data: bytes) -> None:
        raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")

    def close(self) -> None:
        pass


def _dashboard_log(path: Path) -> None:
    record = {
        "audit_id": "a1",
        "ts": "2026-07-12T12:00:00+00:00",
        "action": "retention.apply",
        "args": {},
        "actor_token_fp": "fp",
        "result": "ok",
    }
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")


def test_a_write_on_a_full_disk_is_a_sink_error(tmp_path: Path) -> None:
    sink = RotatingFileSink(tmp_path / "a.jsonl")
    sink._fh.close()
    sink._fh = _FullDisk()  # type: ignore[assignment]
    with pytest.raises(SinkError, match="No space left"):
        sink.write("x\n")
    sink.close()  # already reported: no second error


def test_a_flush_on_a_full_disk_is_a_sink_error(tmp_path: Path) -> None:
    sink = RotatingFileSink(tmp_path / "a.jsonl")
    sink._fh.close()
    sink._fh = _FullDisk()  # type: ignore[assignment]
    with pytest.raises(SinkError, match="No space left"):
        sink.flush()
    sink.close()


def test_a_close_that_cannot_flush_is_a_sink_error(tmp_path: Path) -> None:
    """Nothing reported the loss yet, so close must."""
    sink = RotatingFileSink(tmp_path / "a.jsonl")
    sink._fh.close()
    sink._fh = _FullDisk()  # type: ignore[assignment]
    with pytest.raises(SinkError, match="No space left"):
        sink.close()


def test_a_syslog_send_refused_is_a_sink_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SyslogSink, "_connect", lambda self: _RefusingSocket())
    sink = SyslogSink("127.0.0.1:514", transport="udp")
    with pytest.raises(SinkError, match="Connection refused"):
        sink.write("entry\n")
    assert sink.messages_sent == 0


def test_cli_tail_syslog_daemon_gone_exits_2_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "dash.jsonl"
    _dashboard_log(src)
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(src))
    monkeypatch.setattr(SyslogSink, "_connect", lambda self: _RefusingSocket())

    result = runner.invoke(
        app,
        [
            "audit-log", "tail", "--source", "dashboard",
            "--syslog", "127.0.0.1:514", "--syslog-transport", "udp",
        ],
    )

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    text = " ".join(result.output.split())  # Rich may wrap the line
    assert "audit sink failed" in text
    assert "not delivered" in text


def test_cli_tail_out_on_a_full_disk_exits_2_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "dash.jsonl"
    _dashboard_log(src)
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(src))

    def no_space(fd: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", no_space)

    result = runner.invoke(
        app,
        ["audit-log", "tail", "--source", "dashboard", "--out", str(tmp_path / "o.jsonl")],
    )

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "No space left" in " ".join(result.output.split())
