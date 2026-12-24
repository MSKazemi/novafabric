"""The Python spool writer and the Go side treat a spool directory alike.

Both read ``collector/internal/spool/testdata/format_cases.json``. Python evicted every
segment up to the checkpoint's sequence, so a segment acknowledged only in part was deleted
together with the events the forwarder had not sent yet.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.spool_sink import SpoolSink
from novafabric.collector_cffi import spool as spool_mod
from novafabric.collector_cffi.spool import SpoolFullError, _PurePythonSpool

_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "collector" / "internal" / "spool" / "testdata" / "format_cases.json"
)
_DOC: dict[str, Any] = json.loads(_FIXTURE.read_text(encoding="utf-8"))
_CASES = pytest.mark.parametrize("case", _DOC["cases"], ids=[c["name"] for c in _DOC["cases"]])


def _name(seq: int) -> str:
    return f"{seq:020d}.jsonl"


def _plant(directory: Path, case: dict[str, Any]) -> None:
    for seg in case["segments"]:
        body = "".join(line + "\n" for line in seg["lines"]).encode()
        header = struct.pack("<IQBBH", 1, seg["seq"], 1, 1, 0)
        (directory / _name(seg["seq"])).write_bytes(header + body)
    for other in case.get("others", []):
        (directory / other).touch()
    if case["checkpoint"] is not None:
        (directory / "checkpoint.json").write_text(case["checkpoint"])


def _check_evicted(directory: Path, case: dict[str, Any]) -> None:
    for seg in case["segments"]:
        assert (directory / _name(seg["seq"])).exists() == (seg["seq"] not in case["evicted"])
    for other in case.get("others", []):
        assert (directory / other).exists()


@_CASES
def test_the_file_bound_evicts_only_what_was_sent(tmp_path: Path, case: dict[str, Any]) -> None:
    _plant(tmp_path, case)
    writer = _PurePythonSpool(tmp_path, max_files=1)
    if len(case["evicted"]) < len(case["segments"]):
        with pytest.raises(SpoolFullError):
            writer.write(b'{"e":9}')
    else:
        writer.write(b'{"e":9}')
    _check_evicted(tmp_path, case)


@_CASES
def test_the_byte_bound_evicts_only_what_was_sent(tmp_path: Path, case: dict[str, Any]) -> None:
    _plant(tmp_path, case)
    writer = _PurePythonSpool(tmp_path)
    writer._budget.max_bytes = 1  # nothing fits: everything that may go, goes
    with pytest.raises(SpoolFullError):
        writer.write(b'{"e":9}')
    _check_evicted(tmp_path, case)


@_CASES
def test_the_capture_sink_evicts_only_what_was_sent(tmp_path: Path, case: dict[str, Any]) -> None:
    _plant(tmp_path, case)
    sink = SpoolSink(tmp_path, max_mb=16)
    sink._max_bytes = sink._low_water_bytes = 1
    sink._make_room(1)
    _check_evicted(tmp_path, case)
    assert sink.evicted == len(case["evicted"])


@_CASES
def test_the_next_event_gets_the_same_number(tmp_path: Path, case: dict[str, Any]) -> None:
    _plant(tmp_path, case)
    _PurePythonSpool(tmp_path).write(b'{"e":9}')
    written = (tmp_path / _name(case["next_seq"])).read_bytes()
    assert written[4:12] == struct.pack("<Q", case["next_seq"])
    assert written[16:] == b'{"e":9}\n'


@_CASES
def test_reading_goes_on_at_the_same_offset(tmp_path: Path, case: dict[str, Any]) -> None:
    _plant(tmp_path, case)
    checkpoint = spool_mod._read_checkpoint(tmp_path)
    found = [
        spool_mod._partly_acked(tmp_path / _name(seg["seq"]), seg["seq"], checkpoint)
        for seg in case["segments"]
        if checkpoint is not None
    ]
    assert [offset for offset in found if offset is not None] == (
        [case["resume"]] if "resume" in case else []
    )


def test_the_header_is_the_same() -> None:
    want = _DOC["header"]
    assert spool_mod._encode_segment_header(want["pid"], want["seq"], True).hex() == want["hex"]


@pytest.mark.parametrize("offset", ["8", 1.5, True, [8]])
def test_an_offset_that_is_no_number_evicts_nothing(tmp_path: Path, offset: object) -> None:
    # Go refuses such a checkpoint as a whole; here its sequence still numbers new events.
    _plant(tmp_path, {
        "segments": [{"seq": 0, "lines": ["a"]}, {"seq": 1, "lines": ["b", "c"]}],
        "checkpoint": json.dumps({"last_ack_seq": 1, "last_ack_offset": offset}),
    })
    with pytest.raises(SpoolFullError):
        _PurePythonSpool(tmp_path, max_files=1).write(b"{}")
    assert len(list(tmp_path.glob("*.jsonl"))) == 2


def test_a_segment_that_cannot_be_opened_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant(tmp_path, {
        "segments": [{"seq": 0, "lines": ["a", "b"]}],
        "checkpoint": json.dumps({"last_ack_seq": 0, "last_ack_offset": 2}),
    })
    segment = tmp_path / _name(0)
    real_open = open

    def refuse(file: Any, *args: Any, **kwargs: Any) -> Any:
        if file == segment:
            raise PermissionError(13, "refused", str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", refuse)
    with pytest.raises(SpoolFullError):
        _PurePythonSpool(tmp_path, max_files=1).write(b"{}")
    assert segment.exists()
