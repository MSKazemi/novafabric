"""The CLI readers refuse a record stream over the record limit, whole."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric._record_limit import ENV_MAX_STREAM_RECORDS, TooManyRecordsError
from novafabric.diagnose.attribution import _read_jsonl_counted
from novafabric.diff._engine import CapsuleFileError
from novafabric.diff._engine import _read_jsonl as diff_read
from novafabric.replay._engine import _read_jsonl as replay_read
from novafabric.replay._replayability_summary import _read_member, parse_jsonl


def test_stream_within_the_limit_is_read_whole_and_one_over_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = tmp_path / "tool-calls.jsonl"
    # A blank line is not a record.
    stream.write_text('{"a":1}\n\n{"a":2}\n{"a":3}\n')
    monkeypatch.setenv(ENV_MAX_STREAM_RECORDS, "3")

    assert len(replay_read(stream)) == 3
    assert len(parse_jsonl(_read_member(tmp_path, stream.name, "replayability"))[0]) == 3
    assert len(_read_jsonl_counted(tmp_path, stream.name)[0]) == 3
    assert len(diff_read(stream)[0]) == 3

    monkeypatch.setenv(ENV_MAX_STREAM_RECORDS, "2")
    with pytest.raises(TooManyRecordsError, match="holds 3 records, over the limit of 2"):
        replay_read(stream)
    with pytest.raises(TooManyRecordsError):
        _read_member(tmp_path, stream.name, "replayability")
    with pytest.raises(TooManyRecordsError):
        _read_jsonl_counted(tmp_path, stream.name)
    with pytest.raises(CapsuleFileError, match="over the limit of 2"):
        diff_read(stream)
