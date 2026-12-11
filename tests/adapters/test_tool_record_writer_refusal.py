"""Review of task/tool-record-never-dropped: the writer's encoder can refuse too.

With payloads on (``forensic``) the canonical arguments go into the record as
Python values and are first JSON-encoded by the capsule writer, not by
``build_record``. An argument holding an int over Python's 4300-digit limit
therefore built a record fine, and ``append_tool_call`` raised ``ValueError``
from ``capsule._dumps``; the outer handler logged it and the call still
vanished. The test writer below encodes with the real ``_dumps`` the way
``CapsuleWriter._append`` does, before anything is written.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.adapters import _adk_tool_seam as seam
from novafabric.capture import _tool_codec as codec
from novafabric.capture.capsule import _dumps

REPO = Path(__file__).resolve().parents[2]
_TOOL_SCHEMA = json.loads(
    (REPO / "src" / "novafabric" / "schemas" / "tool-call.schema.json").read_text()
)
BIG = 10**5000


class _EncodingWriter:
    """Encodes each record like ``CapsuleWriter._append`` and keeps the lines."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def append_tool_call(self, rec: dict[str, Any]) -> None:
        self.lines.append(_dumps(rec))


class _Ctx:
    """A tool context with no ``actions``: the hook reports no changed actions."""


@pytest.fixture
def int_limit() -> Iterator[None]:
    previous = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)
    try:
        yield
    finally:
        sys.set_int_max_str_digits(previous)


def _drive(
    monkeypatch: pytest.MonkeyPatch, level: str, arguments: dict[str, Any], value: Any
) -> list[dict[str, Any]]:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    writer = _EncodingWriter()
    hook = seam.AdkToolHook(writer, "0123456789abcdef")  # type: ignore[arg-type]
    ctx = _Ctx()
    hook.before(
        seam.AdkToolCall(
            tool_name="factorial",
            arguments=arguments,
            not_canonical=None,
            function_call_id="call-1",
            mutation_class="read-only",
            tool_class="pkg.Tool",
            qualname="pkg:factorial",
            long_running=False,
            tool_context=ctx,
        )
    )
    hook.after(ctx, value)
    return [json.loads(line) for line in writer.lines]


def test_a_huge_int_argument_with_payloads_on_keeps_the_call(
    monkeypatch: pytest.MonkeyPatch, int_limit: None
) -> None:
    records = _drive(monkeypatch, "forensic", {"n": BIG}, value=1)
    assert len(records) == 1, "the call vanished from tool-calls.jsonl"
    (rec,) = records
    jsonschema.validate(rec, _TOOL_SCHEMA)
    ext = rec["extensions"]
    assert ext[codec.RESULT_CODEC_EXT] == codec.CODEC_NOT_SERVABLE
    assert "ValueError" in ext[codec.NOT_SERVABLE_REASON_EXT]
    assert rec["arguments"] == {} and rec["result"] is None
    assert rec["status"] == "success"


def test_an_ordinary_forensic_call_is_written_once_in_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (rec,) = _drive(monkeypatch, "forensic", {"n": 3}, value=6)
    assert rec["arguments"] == {"n": 3}
    assert rec["extensions"][codec.RESULT_CODEC_EXT] == codec.CODEC_JSON


def test_a_writer_io_error_is_not_retried_as_a_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An OSError is the disk, not the record: no second write is attempted."""
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    calls: list[dict[str, Any]] = []

    class _FullDisk:
        def append_tool_call(self, rec: dict[str, Any]) -> None:
            calls.append(rec)
            raise OSError(28, "No space left on device")

    hook = seam.AdkToolHook(_FullDisk(), "0123456789abcdef")  # type: ignore[arg-type]
    ctx = _Ctx()
    hook.before(
        seam.AdkToolCall(
            tool_name="factorial",
            arguments={"n": 3},
            not_canonical=None,
            function_call_id="call-1",
            mutation_class="read-only",
            tool_class="pkg.Tool",
            qualname="pkg:factorial",
            long_running=False,
            tool_context=ctx,
        )
    )
    hook.after(ctx, 6)  # never raises into the workload
    assert len(calls) == 1
    assert calls[0]["arguments"] == {"n": 3}
