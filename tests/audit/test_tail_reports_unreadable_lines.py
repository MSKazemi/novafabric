"""`nova audit-log tail` says which lines it left out, as `export` does.

The dashboard log has no hash chain, so nothing else reports such a line.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._paths import dashboard_audit_path
from novafabric.audit import siem_export
from novafabric.cli.main import app

GOOD = json.dumps(
    {"ts": "2026-12-24T10:00:00+00:00", "action": "register_asset", "result": "ok"}
).encode()


def _write(data: bytes) -> Path:
    path = dashboard_audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _tail(*args: str) -> tuple[int, str, list[str]]:
    done = CliRunner().invoke(app, ["audit-log", "tail", "--source", "dashboard", *args])
    return done.exit_code, " ".join(done.stderr.split()), done.stdout.splitlines()


@pytest.mark.parametrize(
    "line",
    [b"{broken", b"[" * 100_000, b"9" * 5_000, b"[1, 2]", b"\xff\xfe"],
    ids=["broken", "deep", "huge-number", "list", "not-utf8"],
)
def test_one_pass_counts_and_names_the_lines_it_left_out(line: bytes) -> None:
    _write(b"\n".join([GOOD, line, b"", GOOD, line, b""]))

    code, said, out = _tail()

    assert code == 0
    assert len(out) == 3  # the header and the two readable entries
    assert "streamed 2 entries" in said
    assert "2 line(s) could not be read and are not in the stream: line(s) 2, 5" in said


def test_a_long_list_of_lines_is_cut_but_the_count_is_exact() -> None:
    _write(b"{broken\n" * 25)

    _, said, _ = _tail()

    assert "25 line(s) could not be read" in said
    assert said.endswith("19, 20, …")


def test_a_last_line_without_a_newline_is_named() -> None:
    _write(GOOD + b"\n" + GOOD[:20])

    code, said, out = _tail()

    assert code == 0
    assert len(out) == 2
    assert "line 2 has no line ending yet and is not in the stream" in said


def test_a_readable_log_has_no_such_note() -> None:
    _write(GOOD + b"\n\n")

    code, said, _ = _tail()

    assert code == 0
    assert "not in the stream" not in said


def test_follow_reports_the_line_while_it_runs() -> None:
    """A follower stopped by its service manager never reaches the summary."""
    path = _write(GOOD + b"\n")
    seen: list[int] = []
    seen_while_idle: list[list[int]] = []

    def sleep(_seconds: float) -> None:
        seen_while_idle.append(list(seen))
        if len(seen_while_idle) == 1:
            with path.open("ab") as fh:
                fh.write(b"{broken\n" + GOOD + b"\n")

    result = siem_export.follow_entries(
        source="dashboard",
        fmt="jsonl",
        out=io.StringIO(),
        path=path,
        stop=lambda: len(seen_while_idle) == 2,
        sleep=sleep,
        on_unreadable=seen.append,
    )

    assert seen_while_idle == [[], [2]]
    assert (result.entries_emitted, result.unreadable_count) == (1, 1)


def test_the_follow_command_prints_each_line_as_it_is_met(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(b"{broken\n" + GOOD + b"\n")
    read = siem_export._TailReader.read_available
    calls: list[int] = []

    def read_once(self: siem_export._TailReader) -> object:
        calls.append(1)
        if len(calls) > 1:
            raise KeyboardInterrupt
        return read(self)

    monkeypatch.setattr(siem_export._TailReader, "read_available", read_once)

    code, said, _ = _tail("--follow", "--from-start")

    assert code == 0
    assert said.index("line 1 could not be read") < said.index("streamed 1 entry")
    assert "1 line(s) could not be read and are not in the stream: line(s) 1" in said


@pytest.mark.parametrize("how", ["rename", "truncate"])
@pytest.mark.parametrize(
    ("held_back", "emitted", "unreadable"),
    [(GOOD[:20], 2, [2]), (GOOD, 3, []), (b"", 2, [])],
    ids=["torn", "whole-record", "nothing"],
)
def test_a_held_back_line_is_settled_when_the_log_is_rotated(
    how: str, held_back: bytes, emitted: int, unreadable: list[int]
) -> None:
    """No line ending can still arrive: a whole record is streamed, a torn one is named."""
    path = _write(GOOD + b"\n" + held_back)
    seen: list[int] = []
    idle = 0

    def sleep(_seconds: float) -> None:
        nonlocal idle
        idle += 1
        if idle == 1 and how == "rename":
            path.rename(path.with_suffix(".1"))
            path.write_bytes(GOOD + b"\n")
        elif idle == 1:
            path.write_bytes(b"")
        elif idle == 2 and how == "truncate":
            with path.open("ab") as fh:
                fh.write(GOOD + b"\n")

    result = siem_export.follow_entries(
        source="dashboard",
        fmt="jsonl",
        out=io.StringIO(),
        path=path,
        from_start=True,
        stop=lambda: idle == 3,
        sleep=sleep,
        on_unreadable=seen.append,
    )

    assert result.rotations == 1
    assert result.entries_emitted == emitted
    assert seen == result.unreadable_lines == unreadable
    assert result.unterminated_line is None
