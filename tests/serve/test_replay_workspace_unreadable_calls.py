"""Replay workspace per-call listing: an unreadable stream line is counted, not dropped.

``GET /api/runs/{run_id}/replayability`` lists, for a mocked replay, one row per call
of the replay capsule, up to ``MAX_CALL_ROWS``, with the rest counted in
``calls_not_listed`` (the dashboard then says "N more calls not listed here"). A line
of ``model-calls.jsonl`` / ``tool-calls.jsonl`` that was not JSON (a write cut short
by a crash), or JSON that was not an object, was skipped silently: ``calls_state``
said ``present``, ``calls_not_listed`` said 0, and the listing looked complete while
calls were missing from it. Such a line is now counted in ``calls_not_listed``.

The ``current`` classification still skips bad lines exactly as ``nova replay`` does,
so the two cannot disagree.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from novafabric.serve.routers import replay_workspace
from novafabric.serve.routers.replay_workspace import (
    RecordedReplay,
    _jsonl,
    _jsonl_counted,
    recorded_replays,
)

RUN_ID = "01KRUNUNREADABLECALLS00001"
REPLAY_ID = "01KREPLAYUNREADABLE000001"

_MODEL = json.dumps({"model_call_id": "m-1", "gen_ai.system": "openai"})
_TOOL = json.dumps({"tool_call_id": "t-1", "tool_name": "search"})


def _write_mocked_replay(root: Path, model_lines: list[str], tool_lines: list[str]) -> Path:
    rdir = root / REPLAY_ID
    rdir.mkdir(parents=True)
    (rdir / "replay_result.yaml").write_text(
        yaml.safe_dump(
            {
                "replay_id": REPLAY_ID,
                "replay_of_run_id": RUN_ID,
                "mode": "mocked",
                "status": "success",
                "start_time": "2026-12-01T10:00:00+00:00",
            }
        )
    )
    (rdir / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": REPLAY_ID, "replay_mode": "mocked"})
    )
    (rdir / "model-calls.jsonl").write_text("".join(line + "\n" for line in model_lines))
    (rdir / "tool-calls.jsonl").write_text("".join(line + "\n" for line in tool_lines))
    return rdir


def _only_replay(root: Path) -> RecordedReplay:
    found = recorded_replays(RUN_ID, [root])
    assert found.error is None
    (replay,) = found.listed
    return replay


def test_a_truncated_line_is_counted_as_not_listed(tmp_path: Path) -> None:
    _write_mocked_replay(
        tmp_path,
        model_lines=[_MODEL, '{"model_call_id": "m-2", "gen_ai.sys'],  # cut short by a crash
        tool_lines=[_TOOL],
    )
    replay = _only_replay(tmp_path)
    assert replay.calls_state == "present"
    assert [c.call_id for c in replay.calls] == ["m-1", "t-1"]
    assert replay.calls_not_listed == 1


def test_a_json_line_that_is_not_a_record_is_counted(tmp_path: Path) -> None:
    _write_mocked_replay(tmp_path, model_lines=[_MODEL, "[1, 2]", "42"], tool_lines=[_TOOL])
    replay = _only_replay(tmp_path)
    assert len(replay.calls) == 2
    assert replay.calls_not_listed == 2


def test_unreadable_lines_add_to_the_rows_past_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(replay_workspace, "MAX_CALL_ROWS", 1)
    _write_mocked_replay(tmp_path, model_lines=[_MODEL, "not json"], tool_lines=[_TOOL])
    replay = _only_replay(tmp_path)
    assert len(replay.calls) == 1
    # One readable row past the bound + one unreadable line.
    assert replay.calls_not_listed == 2


def test_a_clean_stream_still_reports_nothing_unlisted(tmp_path: Path) -> None:
    """Control: blank lines are not calls, and a well-formed stream is complete."""
    _write_mocked_replay(tmp_path, model_lines=[_MODEL, "", "   "], tool_lines=[_TOOL])
    replay = _only_replay(tmp_path)
    assert len(replay.calls) == 2
    assert replay.calls_not_listed == 0


def test_jsonl_counted_separates_records_from_unreadable_lines() -> None:
    text = '{"a": 1}\n\nnot json\n[1]\n{"b": 2\n'
    records, unreadable = _jsonl_counted(text)
    assert records == [{"a": 1}, [1]]
    assert unreadable == 2
    assert _jsonl_counted(None) == ([], 0)


def test_classification_reader_is_unchanged() -> None:
    """``_jsonl`` (used for ``current``) still skips bad lines, as ``nova replay`` does."""
    assert _jsonl('{"a": 1}\nnot json\n{"b": 2}\n') == [{"a": 1}, {"b": 2}]
