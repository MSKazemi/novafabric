"""A tool call whose record cannot be built is still recorded, never dropped.

``AdkToolHook._finish`` (shared by the ADK, OpenAI Agents and LangChain seams)
caught any failure of ``build_record`` and logged it at debug level, so the call
vanished from ``tool-calls.jsonl`` and the manifest's ``tool_call_count`` simply
left it out. A concrete trigger: a result (or, with payloads off, an argument)
holding an int over Python's 4300-digit ``int`` -> ``str`` limit -- ``json.dumps``
raises ``ValueError``. The call is now kept as a minimal, not-servable record
naming why.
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

REPO = Path(__file__).resolve().parents[2]
_TOOL_SCHEMA = json.loads(
    (REPO / "src" / "novafabric" / "schemas" / "tool-call.schema.json").read_text()
)
BIG = 10**5000


class _ListWriter:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def append_tool_call(self, rec: dict[str, Any]) -> None:
        self.records.append(rec)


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


def _call(ctx: Any, arguments: dict[str, Any] | None) -> seam.AdkToolCall:
    return seam.AdkToolCall(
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


def _drive(
    monkeypatch: pytest.MonkeyPatch, level: str, arguments: dict[str, Any] | None, **outcome: Any
) -> list[dict[str, Any]]:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    writer = _ListWriter()
    hook = seam.AdkToolHook(writer, "0123456789abcdef")  # type: ignore[arg-type]
    ctx = _Ctx()
    hook.before(_call(ctx, arguments))
    if "error" in outcome:
        hook.on_error(ctx, outcome["error"])
    else:
        hook.after(ctx, outcome["value"])
    return writer.records


def _assert_fallback(rec: dict[str, Any], why: str) -> None:
    jsonschema.validate(rec, _TOOL_SCHEMA)
    ext = rec["extensions"]
    assert ext[codec.RESULT_CODEC_EXT] == codec.CODEC_NOT_SERVABLE
    assert why in ext[codec.NOT_SERVABLE_REASON_EXT]
    assert rec["arguments"] == {} and rec["result"] is None
    assert rec["tool_name"] == "factorial"
    assert ext["io.novafabric.adk_function_call_id"] == "call-1"
    assert "1" + "0" * 49 not in json.dumps(rec)  # no digits of BIG leaked


def test_a_huge_int_result_keeps_the_call(
    monkeypatch: pytest.MonkeyPatch, int_limit: None
) -> None:
    (rec,) = _drive(monkeypatch, "forensic", {"n": 3000}, value={"result": BIG})
    _assert_fallback(rec, "ValueError")
    assert rec["status"] == "success"


def test_a_huge_int_argument_with_payloads_off_keeps_the_call(
    monkeypatch: pytest.MonkeyPatch, int_limit: None
) -> None:
    (rec,) = _drive(monkeypatch, "standard", {"n": BIG}, value=1)
    _assert_fallback(rec, "ValueError")


def test_a_failed_error_record_keeps_status_but_no_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("codec broke")

    monkeypatch.setattr(seam.AdkToolHook, "build_record", boom)
    (rec,) = _drive(monkeypatch, "forensic", {"n": 1}, error=KeyError("secret-key-name"))
    _assert_fallback(rec, "RuntimeError")
    assert rec["status"] == "error"
    assert rec["error"]["type"] == "KeyError"
    assert "secret-key-name" not in json.dumps(rec)


def test_an_ordinary_call_still_gets_the_full_record(monkeypatch: pytest.MonkeyPatch) -> None:
    (rec,) = _drive(monkeypatch, "forensic", {"n": 3}, value=6)
    jsonschema.validate(rec, _TOOL_SCHEMA)
    assert rec["arguments"] == {"n": 3}
    assert rec["result"] == {"value": 6}
    assert rec["extensions"][codec.RESULT_CODEC_EXT] == codec.CODEC_JSON


def test_a_failing_fallback_never_raises_into_the_workload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("both broke")

    monkeypatch.setattr(seam.AdkToolHook, "build_record", boom)
    monkeypatch.setattr(seam.AdkToolHook, "fallback_record", boom)
    assert _drive(monkeypatch, "forensic", {"n": 1}, value=1) == []
