"""Readers report a JSONL stream that ends in a partial record (#273).

A record whose append was cut short (the disk filled, the writer was killed)
leaves a final line with no newline that does not parse. The capture writers no
longer leave one (tests/capture/test_partial_append_leaves_whole_lines.py), but
a capsule written before that, or by a killed process, can still end in one:

* ``nova validate`` fails it with a line naming the stream (exit 1, never a
  traceback);
* ``nova replay`` / ``nova diff`` print one ``warning:`` line on stderr
  (``incomplete_capsule_warning``) instead of silently reading one record less;
* ``nova serve``'s run detail skips the line instead of answering 500, and says
  so in the additive ``unparsed_lines`` field; the forensics timeline reports the
  skipped lines as a gap.

A whole line that does not parse (a record glued onto a partial one by a writer
outside the capture writers) is an advisory ``nova validate`` warning.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._capsule_incomplete import (
    incomplete_capsule_warning,
    torn_final_line,
    torn_jsonl_streams,
    torn_stream_message,
    unparseable_whole_lines,
)
from novafabric.cli.main import app
from novafabric.serve.capsule_loader import (
    UNPARSED_LINES_FIELD,
    load_full_capsule,
    load_jsonl,
    load_jsonl_counted,
)

_TORN = b'{"model_call_id":"m1"}\n{"model_call_id":"m2","resp'


def _capsule(tmp_path: Path, model_calls: bytes) -> Path:
    capsule = tmp_path / "run-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-1\nstatus: success\n")
    for name in ("trace.jsonl", "tool-calls.jsonl", "assets.jsonl"):
        (capsule / name).write_bytes(b"")
    (capsule / "model-calls.jsonl").write_bytes(model_calls)
    return capsule


@pytest.mark.parametrize(
    ("content", "torn"),
    [
        (_TORN, True),
        (b'{"a":1}\n', False),  # whole line
        (b'{"a":1}', False),  # valid JSON without a final newline (hand-written)
        (b"", False),
        (b'{"a":1}\n{not json\n', False),  # malformed but whole: other checks report it
        (b'{"a":1}\n   ', False),  # trailing blanks only
        (b'{"a":"\xe2\x82', True),  # cut inside a multi-byte character
    ],
    ids=["torn", "whole", "no-newline-valid", "empty", "malformed-whole", "blank", "utf8-cut"],
)
def test_torn_final_line(tmp_path: Path, content: bytes, torn: bool) -> None:
    (tmp_path / "s.jsonl").write_bytes(content)
    assert torn_final_line(tmp_path, "s.jsonl") is torn


def test_torn_final_line_never_raises_or_follows_a_link(tmp_path: Path) -> None:
    assert torn_final_line(tmp_path, "missing.jsonl") is False
    assert torn_final_line(tmp_path / "no-dir", "s.jsonl") is False
    if sys.platform != "win32":
        target = tmp_path / "target.jsonl"
        target.write_bytes(_TORN)
        os.symlink(target, tmp_path / "link.jsonl")
        assert torn_final_line(tmp_path, "link.jsonl") is False


def test_torn_jsonl_streams_names_each_torn_stream(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, _TORN)
    (capsule / "file_events.jsonl").write_bytes(b'{"x":')
    assert torn_jsonl_streams(capsule) == ["file_events.jsonl", "model-calls.jsonl"]
    assert torn_jsonl_streams(tmp_path / "absent") == []


def test_nova_validate_fails_a_torn_stream(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, _TORN)
    result = CliRunner().invoke(app, ["validate", str(capsule)])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 1, result.output
    flat = " ".join(result.output.split())
    assert "model-calls.jsonl: the last line is a partial record" in flat


def test_nova_validate_does_not_report_a_whole_stream(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, b'{"model_call_id":"m1"}\n')
    result = CliRunner().invoke(app, ["validate", str(capsule)])
    assert "partial record" not in " ".join(result.output.split())


def test_replay_and_diff_warning_names_the_torn_stream(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, _TORN)
    warning = incomplete_capsule_warning(capsule, "nova replay")
    assert warning is not None
    assert warning.startswith("warning: ")
    assert torn_stream_message("model-calls.jsonl") in warning
    assert "nova replay reads what was recorded" in warning

    other = tmp_path / "b"
    other.mkdir()
    whole = _capsule(other, b'{"model_call_id":"m1"}\n')
    assert incomplete_capsule_warning(whole, "nova diff") is None


def test_serve_loader_skips_and_counts_the_partial_record(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, _TORN)
    records, skipped = load_jsonl_counted(capsule, "model-calls.jsonl")
    assert [r["model_call_id"] for r in records] == ["m1"]
    assert skipped == 1
    assert load_jsonl(capsule, "model-calls.jsonl") == records  # never raises

    detail = load_full_capsule(capsule)  # used to raise JSONDecodeError (a 500)
    assert detail[UNPARSED_LINES_FIELD] == {"model-calls.jsonl": 1}
    assert [r["model_call_id"] for r in detail["model_calls"]] == ["m1"]


def test_serve_detail_of_a_clean_capsule_has_no_unparsed_field(tmp_path: Path) -> None:
    detail = load_full_capsule(_capsule(tmp_path, b'{"model_call_id":"m1"}\n'))
    assert UNPARSED_LINES_FIELD not in detail


def test_serve_loader_skips_non_utf8_and_non_object_lines(tmp_path: Path) -> None:
    (tmp_path / "trace.jsonl").write_bytes(b'{"a":1}\n\xff\xfe\n[1, 2]\n{"b":2}\n')
    records, skipped = load_jsonl_counted(tmp_path, "trace.jsonl")
    assert records == [{"a": 1}, {"b": 2}]
    assert skipped == 2


def test_unparseable_whole_lines_counts_only_terminated_lines(tmp_path: Path) -> None:
    (tmp_path / "s.jsonl").write_bytes(b'{"a":1}\n{"b":2,"x{"c":3}\n\n\xff\n{"d":')
    assert unparseable_whole_lines(tmp_path, "s.jsonl") == (2, 2)
    assert unparseable_whole_lines(tmp_path, "missing.jsonl") == (0, None)


def test_nova_validate_warns_about_a_glued_line(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, b'{"model_call_id":"m1"}\n{"model_call_id":"m2","x{"m":3}\n')
    result = CliRunner().invoke(app, ["validate", str(capsule)])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    flat = " ".join(result.output.split())
    assert "model-calls.jsonl: 1 line(s) are not valid JSON objects (first at line 2)" in flat
    assert "partial record" not in flat  # the stream ends in a whole line


def test_nova_validate_reports_a_torn_lineage_line_once(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, b"")
    (capsule / "lineage.jsonl").write_bytes(b'{"edge":')
    result = CliRunner().invoke(app, ["validate", str(capsule)])
    flat = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert flat.count("lineage.jsonl") == 1, result.output


def test_forensics_timeline_reports_skipped_lines_as_a_gap(tmp_path: Path) -> None:
    from novafabric.serve.routers.forensics import _collect_evidence

    capsule = _capsule(
        tmp_path,
        b'{"call_id":"c1","started_at":"2026-07-24T10:00:01+00:00"}\n{"call_id":"c2","sta',
    )
    manifest = {"run_id": "run-1", "created_at": "2026-07-24T10:00:00+00:00"}
    events, gaps = _collect_evidence("run-1", capsule, manifest)
    assert any("1 unparseable line(s) in model-calls.jsonl skipped" in g for g in gaps), gaps
    assert any("c1" in e.detail for e in events)
