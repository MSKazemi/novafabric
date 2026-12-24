"""``nova validate`` fails a garbled whole line in a strict capsule stream (#273).

The readers of ``scores.jsonl``, ``comments.jsonl``, ``attestations.jsonl`` and the
migration's ``lineage.jsonl`` edge (``STRICT_STREAM_FILES``) refuse a file holding a
whole line that is not valid JSON (the score and comment readers refuse such a
file; ``attestations.jsonl`` holds evidence records only its append path writes):
such a line is an error (exit 1) naming the stream and its first bad line. In any
other capsule-root ``*.jsonl`` stream the readers skip the line, so it stays an
advisory warning (exit 0). An unterminated final line is the torn-stream check's
to report; the whole-line count never includes it, so it is never reported twice.

Each strict stream is checked by name: 64 other streams (the cap of
``capsule_jsonl_streams``) cannot push one out of view. A strict stream present
but unreadable is an error. A line nested deeper than the JSON decoder allows
counts as not valid JSON instead of crashing ``nova validate``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._capsule_incomplete import (
    STRICT_STREAM_FILES,
    is_partial_record,
    scan_whole_lines,
    unparseable_whole_lines,
)
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app

runner = CliRunner()

_GLUED = b'{"a":1}\n{"b":2,"x{"c":3}\n{"d":4}\n'

#: Deep enough that the stdlib JSON decoder raises RecursionError (bounded: 100 kB).
_DEEP = b"[" * 100_000


def _capsule(tmp_path: Path) -> Path:
    """A real capsule that validates (exit 0) before the test edits a stream."""
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    return orch.run(command=[sys.executable, "-c", "pass"]).capsule_dir


def _validate(capsule: Path) -> tuple[int, str]:
    result = runner.invoke(app, ["validate", str(capsule)])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result.exit_code, " ".join(result.output.split())


def test_the_strict_set_is_the_documented_one() -> None:
    assert set(STRICT_STREAM_FILES) == {
        "scores.jsonl",
        "comments.jsonl",
        "attestations.jsonl",
        "lineage.jsonl",
    }


def test_a_clean_capsule_still_validates(tmp_path: Path) -> None:
    code, out = _validate(_capsule(tmp_path))
    assert code == 0, out
    assert "Valid capsule" in out


@pytest.mark.parametrize("name", ["scores.jsonl", "comments.jsonl", "attestations.jsonl"])
def test_a_garbled_line_in_a_strict_stream_fails(tmp_path: Path, name: str) -> None:
    capsule = _capsule(tmp_path)
    (capsule / name).write_bytes(_GLUED)
    code, out = _validate(capsule)
    assert code == 1, out
    assert f"✗ {name}: 1 line(s) are not valid JSON objects (first at line 2)" in out
    assert "Valid capsule" not in out


def test_the_error_counts_every_bad_line_and_names_the_first(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "scores.jsonl").write_bytes(b'{"a":1}\n\n{oops\n{"b":2}\n\xff\xfe\n')
    code, out = _validate(capsule)
    assert code == 1, out
    assert "scores.jsonl: 2 line(s) are not valid JSON objects (first at line 3)" in out


def test_a_garbled_lineage_line_still_fails_once(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "lineage.jsonl").write_bytes(b"{not json\n")
    code, out = _validate(capsule)
    assert code == 1, out
    assert out.count("lineage.jsonl") == 1, out


@pytest.mark.parametrize("name", ["model-calls.jsonl", "file_events.jsonl"])
def test_a_garbled_line_elsewhere_stays_a_warning(tmp_path: Path, name: str) -> None:
    capsule = _capsule(tmp_path)
    (capsule / name).write_bytes(_GLUED)
    code, out = _validate(capsule)
    assert code == 0, out
    assert f"⚠ {name}: 1 line(s) are not valid JSON objects (first at line 2)" in out
    assert f"✗ {name}" not in out
    assert "Valid capsule" in out


def test_a_torn_final_line_in_a_strict_stream_is_not_counted_as_garbled(
    tmp_path: Path,
) -> None:
    """The partial final record is reported once, by the torn-stream check."""
    capsule = _capsule(tmp_path)
    (capsule / "scores.jsonl").write_bytes(b'{"a":1}\n{"b":')
    code, out = _validate(capsule)
    assert code == 1, out
    assert "scores.jsonl: the last line is a partial record" in out
    assert "not valid JSON objects (first at line" not in out
    assert out.count("scores.jsonl") == 1, out


def _flood(capsule: Path) -> None:
    """64 well-formed streams that sort before every strict stream name."""
    for i in range(64):
        (capsule / f"a{i:02d}.jsonl").write_bytes(b'{"x":1}\n')


def test_a_flood_of_other_streams_cannot_hide_a_garbled_strict_stream(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _flood(capsule)
    (capsule / "scores.jsonl").write_bytes(b'{"a":1}\n{oops\n')
    code, out = _validate(capsule)
    assert code == 1, out
    assert "✗ scores.jsonl: 1 line(s) are not valid JSON objects (first at line 2)" in out


def test_a_flood_of_other_streams_cannot_hide_a_torn_strict_stream(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _flood(capsule)
    (capsule / "comments.jsonl").write_bytes(b'{"a":1}\n{"b":')
    code, out = _validate(capsule)
    assert code == 1, out
    assert "comments.jsonl: the last line is a partial record" in out
    assert out.count("comments.jsonl") == 1, out


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions that apply to the test user",
)
def test_an_unreadable_strict_stream_fails(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    scores = capsule / "scores.jsonl"
    scores.write_bytes(b'{"a":1}\n')
    scores.chmod(0)
    try:
        count, first, unreadable = scan_whole_lines(capsule, "scores.jsonl")
        assert (count, first) == (0, None)
        assert unreadable
        assert unparseable_whole_lines(capsule, "scores.jsonl") == (0, None)
        code, out = _validate(capsule)
    finally:
        scores.chmod(0o644)
    assert code == 1, out
    assert "✗ scores.jsonl: present but unreadable" in out


def test_a_directory_at_a_strict_stream_name_fails(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "attestations.jsonl").mkdir()
    code, out = _validate(capsule)
    assert code == 1, out
    assert "attestations.jsonl: present but not a regular file" in out


def test_a_missing_stream_is_not_unreadable(tmp_path: Path) -> None:
    assert scan_whole_lines(tmp_path, "scores.jsonl") == (0, None, None)


def test_a_too_deeply_nested_line_counts_as_not_json(tmp_path: Path) -> None:
    with pytest.raises(RecursionError):  # the precondition this test relies on
        json.loads(_DEEP.decode())
    (tmp_path / "s.jsonl").write_bytes(b'{"a":1}\n' + _DEEP + b"\n")
    assert unparseable_whole_lines(tmp_path, "s.jsonl") == (1, 2)
    assert is_partial_record(_DEEP) is True


@pytest.mark.parametrize("name", ["scores.jsonl", "file_events.jsonl"])
def test_validate_survives_a_too_deeply_nested_line(tmp_path: Path, name: str) -> None:
    capsule = _capsule(tmp_path)
    (capsule / name).write_bytes(_DEEP + b"\n")
    code, out = _validate(capsule)
    marker = "✗" if name in STRICT_STREAM_FILES else "⚠"
    assert code == (1 if name in STRICT_STREAM_FILES else 0), out
    assert f"{marker} {name}: 1 line(s) are not valid JSON objects (first at line 1)" in out


def test_validate_survives_a_too_deeply_nested_torn_final_line(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "scores.jsonl").write_bytes(b'{"a":1}\n' + _DEEP)
    code, out = _validate(capsule)
    assert code == 1, out
    assert "scores.jsonl: the last line is a partial record" in out


def test_validate_survives_a_too_deeply_nested_lineage_line(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "lineage.jsonl").write_bytes(_DEEP + b"\n")
    code, out = _validate(capsule)
    assert code == 1, out
    assert "lineage.jsonl line 1: invalid JSON: nested too deeply" in out
