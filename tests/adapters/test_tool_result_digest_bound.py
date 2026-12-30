"""The default-level cost of a tool result is bounded: redact-then-digest runs up to 64 KiB.

At a capture level that keeps no values, the tool hook masks a result with the secret
rules in the workload's thread and keeps a digest of the masked value. That work grows
with the result, so it stops at ``RESULT_DIGEST_MAX_BYTES`` (bytes of the canonical
JSON): a larger result is not scanned and leaves nothing of itself in the record.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from novafabric.adapters import _adk_tool_seam as adk
from novafabric.adapters._pydantic_ai_tool_seam import PydanticAiToolHook
from novafabric.capture import _tool_codec as codec

HOOKS = pytest.mark.parametrize(
    "hook_class", [adk.AdkToolHook, PydanticAiToolHook], ids=["google-adk", "pydantic-ai"]
)
#: Two pieces, so that no scanner reads a key in this file.
SECRET = "ghp_" + "a1B2" * 9
#: The documented bound, written out so that a change of the constant fails here.
BOUND = 64 * 1024
#: The quotes of the canonical JSON string.
QUOTES = 2


class _Writer:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def append_tool_call(self, record: dict[str, Any]) -> None:
        self.records.append(record)


class _Ctx:
    """A tool context with no ``actions``."""


def _record(
    monkeypatch: pytest.MonkeyPatch, hook_class: type[adk.AdkToolHook], result: str
) -> tuple[dict[str, Any], list[Any]]:
    """The record of one call at the default level, and every value the rules were run on."""
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    scanned: list[Any] = []
    real = codec.redact_for_digest

    def spy(value: Any, *, pack: str | None = None) -> Any:
        scanned.append(value)
        return real(value, pack=pack)

    monkeypatch.setattr(codec, "redact_for_digest", spy)
    writer = _Writer()
    hook = hook_class(writer, "0123456789abcdef")  # type: ignore[arg-type]
    ctx = _Ctx()
    hook.before(
        adk.AdkToolCall(
            tool_name="read",
            arguments={"path": "a.txt"},
            not_canonical=None,
            function_call_id="call-1",
            mutation_class="read-only",
            tool_class="pkg.Tool",
            qualname="pkg:read",
            long_running=False,
            tool_context=ctx,
        )
    )
    hook.after(ctx, result)
    (record,) = writer.records
    return record, scanned


def _result(size: int) -> str:
    """A result of *size* bytes as canonical JSON, with a secret in it."""
    text = f"{SECRET} " + "word " * (size // 5)
    return text[: size - QUOTES]


@HOOKS
def test_a_result_up_to_the_bound_is_digested_after_redaction(
    monkeypatch: pytest.MonkeyPatch, hook_class: type[adk.AdkToolHook]
) -> None:
    result = _result(BOUND)

    record, scanned = _record(monkeypatch, hook_class, result)

    assert result in scanned
    masked = result.replace(SECRET, "[REDACTED:github-token]")
    assert record["extensions"][codec.RESULT_DIGEST_EXT] == codec._digest(json.dumps(masked))
    assert record["result"] is None
    assert SECRET not in json.dumps(record)


@HOOKS
def test_a_result_over_the_bound_is_not_scanned_and_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, hook_class: type[adk.AdkToolHook]
) -> None:
    result = _result(BOUND + 1)

    record, scanned = _record(monkeypatch, hook_class, result)

    assert result not in scanned
    assert scanned == [{"path": "a.txt"}]  # only the arguments, for the matching digest
    assert codec.RESULT_DIGEST_EXT not in record["extensions"]
    assert record["result"] is None
    assert SECRET not in json.dumps(record)
