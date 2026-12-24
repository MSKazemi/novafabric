"""Gemini model-call records name the model and carry the reported token usage.

The request names the model in the URL path, not the body, and the reply reports
``modelVersion`` and ``usageMetadata``; none of these was read, so records said
``unknown`` and zero tokens. A count Gemini did not report is absent from ``nova.usage``.
Every payload here is synthetic.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import jsonschema
import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import install_all, uninstall_all
from novafabric.capture.hooks._otel_genai import extract_request_attributes
from novafabric.cost.pricing_catalog import (
    MergedCatalog,
    PricingEntry,
    charge_gaps,
    cost_for_model_call_record,
)
from novafabric.proxy.api_proxy import ApiProxy

httpx = pytest.importorskip("httpx")

SCHEMA = json.loads(
    (Path(__file__).parents[2] / "src/novafabric/schemas/model-call.schema.json").read_text())
HOST = "https://generativelanguage.googleapis.com"
PATH = "/v1beta/models/gemini-fx:generateContent"
STREAM_PATH = "/v1beta/models/gemini-fx:streamGenerateContent"
VERTEX = ("https://us-central1-aiplatform.googleapis.com/v1/projects/p/locations/us-central1/"
          "publishers/google/models/gemini-fx:generateContent")
CONTENTS = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}
USAGE = {"promptTokenCount": 7, "candidatesTokenCount": 3, "totalTokenCount": 10}


def _reply(text: str, *, finish: str | None = "STOP", usage: dict[str, Any] | None = None,
           version: str | None = "gemini-fx-001") -> dict[str, Any]:
    candidate: dict[str, Any] = {"content": {"role": "model", "parts": [{"text": text}]}}
    if finish:
        candidate["finishReason"] = finish
    body: dict[str, Any] = {"candidates": [candidate]}
    if usage is not None:
        body["usageMetadata"] = usage
    if version is not None:
        body["modelVersion"] = version
    return body


def _sse(*events: dict[str, Any]) -> list[bytes]:
    return [f"data: {json.dumps(event)}\r\n\r\n".encode() for event in events]


@pytest.fixture
def capsule(tmp_path: Path) -> Iterator[Path]:
    uninstall_all()
    writer = CapsuleWriter("run-gemini-usage", tmp_path)
    writer.open()
    token = install_all(writer, "0" * 16)
    try:
        yield writer.capsule_dir
    finally:
        uninstall_all(token)


def _record(directory: Path) -> dict[str, Any]:
    (line,) = (directory / "model-calls.jsonl").read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    jsonschema.validate(record, SCHEMA)
    return record


def _post(response: Any, path: str = PATH) -> None:
    transport = httpx.MockTransport(lambda request: response)
    with httpx.Client(transport=transport) as client:
        client.post(HOST + path, json=CONTENTS)


def _stream(chunks: list[bytes], *, read: int | None = None) -> None:
    response = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=iter(chunks))
    transport = httpx.MockTransport(lambda request: response)
    with httpx.Client(transport=transport) as client:
        url = HOST + STREAM_PATH + "?alt=sse"
        with client.stream("POST", url, json=CONTENTS) as reply:
            for count, _data in enumerate(reply.iter_raw(), 1):
                if count == read:
                    break


@pytest.mark.parametrize(
    ("system", "url", "body", "model"),
    [
        ("gcp.gemini", HOST + PATH, CONTENTS, "gemini-fx"),
        ("gcp.gemini", HOST + STREAM_PATH + "?alt=sse", CONTENTS, "gemini-fx"),
        ("gcp.vertex_ai", VERTEX, CONTENTS, "gemini-fx"),
        ("gcp.gemini", HOST + "/v1beta/tunedModels/mine:generateContent", CONTENTS,
         "tunedModels/mine"),
        # The body's own name wins over the path.
        ("gcp.gemini", HOST + PATH, {"model": "models/from-body"}, "models/from-body"),
        # Nothing names a model: an endpoint id is not one, nor is a listing.
        ("gcp.vertex_ai", VERTEX.replace("publishers/google/models/gemini-fx", "endpoints/12"),
         CONTENTS, "unknown"),
        ("gcp.gemini", HOST + "/v1beta/models", {}, "unknown"),
        # Another provider's path is not read this way.
        ("openai", "https://api.openai.com/v1/models/x:generateContent", {}, "unknown"),
    ],
)
def test_the_requested_model_comes_from_the_body_else_the_gemini_path(
    system: str, url: str, body: dict[str, Any], model: str,
) -> None:
    attrs = extract_request_attributes(body, url=url, gen_ai_system=system)
    assert attrs["gen_ai.request.model"] == model
    assert attrs["gen_ai.response.model"] == model


def test_a_buffered_reply_is_read_verbatim(capsule: Path) -> None:
    usage = {**USAGE, "cachedContentTokenCount": 2, "thoughtsTokenCount": 5,
             "toolUsePromptTokenCount": 4, "totalTokenCount": 19}
    _post(httpx.Response(200, json=_reply("hi", usage=usage)))
    record = _record(capsule)
    assert record["gen_ai.request.model"] == "gemini-fx"
    assert record["gen_ai.response.model"] == "gemini-fx-001"
    assert record["gen_ai.usage.input_tokens"] == 7
    assert record["gen_ai.usage.output_tokens"] == 8  # candidates 3 + thoughts 5
    assert record["nova.usage"] == {
        "input_tokens": 7, "output_tokens": 3, "cached_tokens": 2, "reasoning_tokens": 5,
        "total_tokens": 19, "extra": {"tool_use_prompt_tokens": 4},
    }


def test_a_count_the_reply_does_not_report_is_absent(capsule: Path) -> None:
    _post(httpx.Response(200, json=_reply("hi", usage={"promptTokenCount": 7})))
    assert _record(capsule)["nova.usage"] == {"input_tokens": 7}


def test_a_reply_without_usage_has_an_empty_usage_block(capsule: Path) -> None:
    _post(httpx.Response(200, json=_reply("hi", version=None)))
    record = _record(capsule)
    assert record["nova.usage"] == {}
    assert record["gen_ai.response.model"] == "gemini-fx"  # nothing else named one


def test_a_stream_takes_the_last_counts(capsule: Path) -> None:
    first = _reply("Bon", finish=None, usage={"promptTokenCount": 7, "totalTokenCount": 7})
    _stream(_sse(first, _reply("jour", usage=USAGE)))
    record = _record(capsule)
    assert record["gen_ai.response.model"] == "gemini-fx-001"
    assert record["nova.usage"] == {
        "input_tokens": 7, "output_tokens": 3, "total_tokens": 10}


def test_an_abandoned_stream_has_no_output_count(capsule: Path) -> None:
    """A running count before the finish reason is not the call's output count."""
    first = _reply("Bon", finish=None, usage={**USAGE, "thoughtsTokenCount": 2})
    _stream(_sse(first, _reply("jour", usage=USAGE)), read=1)
    record = _record(capsule)
    assert record["gen_ai.response.model"] == "gemini-fx-001"
    assert record["gen_ai.usage.input_tokens"] == 7
    assert record["nova.usage"] == {"input_tokens": 7}


def test_a_stream_sent_as_a_json_array_is_read(capsule: Path) -> None:
    body = [_reply("Bon", finish=None, usage={"promptTokenCount": 7}), _reply("jour", usage=USAGE)]
    _post(httpx.Response(200, json=body), path=STREAM_PATH)
    record = _record(capsule)
    assert record["gen_ai.response.model"] == "gemini-fx-001"
    assert record["nova.usage"] == {
        "input_tokens": 7, "output_tokens": 3, "total_tokens": 10}


@pytest.mark.parametrize("content_type", ["application/json", "text/event-stream"])
def test_the_api_proxy_record_names_the_model_and_usage(
    tmp_path: Path, content_type: str,
) -> None:
    streamed = content_type == "text/event-stream"
    reply = _reply("hi", usage=USAGE)
    body = b"".join(_sse(reply)) if streamed else json.dumps(reply).encode()
    writer = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=HOST,
                     writer=writer, parent_span_id="0" * 16)
    response = MagicMock(status_code=200, content=body, headers={"content-type": content_type})
    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(
            method="POST", path=STREAM_PATH if streamed else PATH, headers={},
            body=json.dumps(CONTENTS).encode())
    record = _record(writer.capsule_dir)
    assert record["gen_ai.request.model"] == "gemini-fx"
    assert record["gen_ai.response.model"] == "gemini-fx-001"
    assert record["gen_ai.usage.input_tokens"] == 7
    assert record["nova.usage"]["output_tokens"] == 3


@pytest.mark.parametrize(
    ("system", "model", "total", "rates", "amount"),
    [
        # No cached or reasoning rate: thoughts are charged as output.
        ("gcp.gemini", "gemini-fx", 1500, {}, 1000 * 1 + 500 * 10),
        # A cached rate takes the cache reads out of input.
        ("gcp.gemini", "gemini-fx", 1500, {"cached": 0.5}, 600 * 1 + 400 * 0.5 + 500 * 10),
        ("gcp.gemini", "gemini-fx", 1500, {"reasoning": 20}, 1000 * 1 + 200 * 10 + 300 * 20),
        # A total that leaves no room for thoughts: they are inside the output count.
        ("gcp.gemini", "gemini-fx", 1200, {}, 1000 * 1 + 200 * 10),
        # Another vendor's model on Vertex counts cache reads beside input.
        ("gcp.vertex_ai", "claude-fx", 1500, {"cached": 0.5},
         1000 * 1 + 400 * 0.5 + 200 * 10),
    ],
)
def test_each_gemini_token_is_priced_once(
    system: str, model: str, total: int, rates: dict[str, float], amount: float,
) -> None:
    entry = PricingEntry.model_validate({
        "model_id": model, "currency": "USD",
        "pricing": {k: {"amount": v} for k, v in {"input": 1, "output": 10, **rates}.items()},
    })
    catalog = MergedCatalog(
        entries={model: (entry,)}, layers={model: "explicit"}, digest="x", warnings=())
    record = {
        "gen_ai.system": system, "gen_ai.request.model": model,
        "nova.usage": {"input_tokens": 1000, "output_tokens": 200, "cached_tokens": 400,
                       "reasoning_tokens": 300, "total_tokens": total},
    }
    cost = cost_for_model_call_record(record, catalog)
    assert cost is not None
    assert cost["amount"] == pytest.approx(amount / 1000)
    assert "cached_tokens" not in charge_gaps(record, entry)[1]
