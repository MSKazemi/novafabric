"""A sink that cannot be opened is a SinkError, so `nova audit-log tail` exits 2 cleanly.

`nova audit-log tail` turns a SinkError into a one-line error and exit 2. An
`--out` path that cannot be opened (a directory, no permission) raised
OSError, and a syslog port past 65535 raised OverflowError from
``socket.connect``; both escaped that handler as a traceback.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.audit.sinks import RotatingFileSink, SinkError, SyslogSink
from novafabric.cli.main import app

runner = CliRunner()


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


def test_an_out_path_that_is_a_directory_is_a_sink_error(tmp_path: Path) -> None:
    target = tmp_path / "logs"
    target.mkdir()
    with pytest.raises(SinkError, match="cannot open"):
        RotatingFileSink(target)


def test_an_out_path_under_a_file_is_a_sink_error(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(SinkError, match="cannot open"):
        RotatingFileSink(blocker / "audit.jsonl")


@pytest.mark.parametrize("address", ["127.0.0.1:70000", "127.0.0.1:0", "[::1]:65536"])
def test_a_syslog_port_out_of_range_is_a_sink_error(address: str) -> None:
    with pytest.raises(SinkError, match="1-65535"):
        SyslogSink(address, transport="udp")


def test_a_valid_out_path_still_opens_and_appends(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    path.write_text("old\n", encoding="utf-8")
    with RotatingFileSink(path) as sink:
        sink.write("new\n")
    assert path.read_text(encoding="utf-8") == "old\nnew\n"


def test_cli_tail_out_to_a_directory_exits_2_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "dash.jsonl"
    _dashboard_log(src)
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(src))
    target = tmp_path / "logs"
    target.mkdir()

    result = runner.invoke(
        app, ["audit-log", "tail", "--source", "dashboard", "--out", str(target)]
    )

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "cannot open" in result.output


def test_cli_tail_syslog_port_out_of_range_exits_2_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "dash.jsonl"
    _dashboard_log(src)
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(src))

    result = runner.invoke(
        app,
        [
            "audit-log", "tail", "--source", "dashboard",
            "--syslog", "127.0.0.1:70000", "--syslog-transport", "udp",
        ],
    )

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "1-65535" in result.output
