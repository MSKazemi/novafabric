"""Trace ingest: shared scope text is read once, and nested JSON stays encodable."""

from __future__ import annotations

import json
from typing import Any

import pytest

from novafabric.otel import genai_ingest
from novafabric.otel.genai_ingest import ingest_otlp_json

_KEY = b"k" * 32
#: One half of a surrogate pair, as a JSON text writes it: it has no UTF-8 form.
_HALF = "\\ud800"


class _Counted(str):
    """A string that counts the reads of its whole length by ``strip``."""

    strips = 0

    def strip(self, chars: str | None = None) -> str:
        type(self).strips += 1
        return super().strip(chars)


def _span(number: int, attributes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"traceId": "a" * 32, "spanId": f"{number:016x}", "attributes": attributes or []}


def _export(*scope_blocks: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": list(scope_blocks)}]}


@pytest.mark.parametrize(("name", "sourced"), [("  lib", True), ("   ", False)])
def test_the_scope_name_is_stripped_once_however_many_spans_it_holds(
    name: str, sourced: bool
) -> None:
    _Counted.strips = 0
    block = {"scope": {"name": _Counted(name)}, "spans": [_span(i) for i in range(1, 51)]}

    result = ingest_otlp_json(_export(block), digest_key=_KEY)

    assert _Counted.strips == 1
    assert ("source_missing" not in result.status_reasons) is sourced


def test_equal_scope_text_of_two_blocks_is_one_string() -> None:
    """Else each span of the second block compares the whole text with the first's."""

    def block(number: int) -> dict[str, Any]:
        # Built at run time: two equal strings, not one object twice.
        return {
            "scope": {"name": "".join(["n"] * 5000), "version": "".join(["v"] * 5000)},
            "schemaUrl": "".join(["u"] * 5000),
            "spans": [_span(number)],
        }

    first, second = genai_ingest._parse_export(_export(block(1), block(2)))

    assert first["scope"][0] is second["scope"][0]
    assert first["scope"][1] is second["scope"][1]
    assert first["schema_url"] is second["schema_url"]


def _text(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(
            [
                _text("openinference.span.kind", "LLM"),
                _text("llm.invocation_parameters", f'{{"stop": ["{_HALF}"]}}'),
            ],
            id="invocation-parameters",
        ),
        pytest.param(
            [
                _text("gen_ai.operation.name", "chat"),
                _text(
                    "gen_ai.output.messages",
                    f'[{{"role": "{_HALF}", "finish_reason": "{_HALF}",'
                    f' "parts": [{{"type": "{_HALF}"}}, {{"type": "tool_call",'
                    f' "id": "{_HALF}", "name": "{_HALF}"}}]}}]',
                ),
            ],
            id="message-labels",
        ),
    ],
)
def test_text_of_a_json_attribute_can_be_encoded(attributes: list[dict[str, Any]]) -> None:
    result = ingest_otlp_json(_export({"spans": [_span(1, attributes)]}), digest_key=_KEY)

    record = json.dumps(result.model_calls, ensure_ascii=False)
    assert "�" in record
    record.encode("utf-8")
