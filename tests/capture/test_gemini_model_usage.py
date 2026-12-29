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
    measured_tokens,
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


def _records(directory: Path) -> list[dict[str, Any]]:
    lines = (directory / "model-calls.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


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


def _thinking_only(total: int | None) -> dict[str, Any]:
    """Every output token went to thinking: Gemini then leaves ``candidatesTokenCount`` out."""
    usage = {"promptTokenCount": 7, "thoughtsTokenCount": 5}
    return usage if total is None else {**usage, "totalTokenCount": total}


@pytest.mark.parametrize("streamed", [False, True])
def test_a_reply_that_only_thought_reports_its_thoughts_as_output(
    capsule: Path, streamed: bool,
) -> None:
    reply = _reply("", finish="MAX_TOKENS", usage=_thinking_only(12))
    if streamed:
        _stream(_sse(reply))
    else:
        _post(httpx.Response(200, json=reply))
    record = _record(capsule)
    assert record["gen_ai.usage.output_tokens"] == 5
    assert record["nova.usage"] == {
        "input_tokens": 7, "reasoning_tokens": 5, "total_tokens": 12}
    assert measured_tokens(record) == (7, 5)


@pytest.mark.parametrize("total", [None, 15])
def test_thoughts_are_not_the_output_when_the_total_does_not_say_so(
    capsule: Path, total: int | None,
) -> None:
    _post(httpx.Response(200, json=_reply("hi", usage=_thinking_only(total))))
    record = _record(capsule)
    assert "output_tokens" not in record["nova.usage"]
    assert measured_tokens(record) == (7, None)


# The Interactions API: the reply names ``model``, and its usage has its own names.
INTERACTIONS = "/v1beta/interactions"
INTERACTION_USAGE = {
    "total_input_tokens": 7, "total_output_tokens": 3, "total_thought_tokens": 5,
    "total_cached_tokens": 2, "total_tool_use_tokens": 4, "total_tokens": 19,
    "input_tokens_by_modality": [{"modality": "text", "tokens": 7}],
}


def _interaction(status: str = "completed", **fields: Any) -> dict[str, Any]:
    return {"id": "int_1", "status": status, "model": "gemini-fx-001", **fields}


def _interaction_reply(*, streamed: bool, completed: bool = True) -> tuple[str, bytes]:
    """``(content type, body)`` of a reply to ``interactions.create``."""
    done = _interaction(usage=INTERACTION_USAGE)
    if not streamed:
        return "application/json", json.dumps(done).encode()
    events: list[dict[str, Any]] = [
        {"event_type": "interaction.created", "interaction": _interaction("in_progress")},
        {"event_type": "step.delta", "index": 0, "delta": {"type": "text", "text": "hi"}},
    ]
    if completed:
        events.append({"event_type": "interaction.completed", "interaction": done})
    return "text/event-stream", b"".join(_sse(*events))


def _interact(content_type: str, body: bytes, method: str = "POST") -> None:
    response = httpx.Response(200, headers={"content-type": content_type}, content=body)
    transport = httpx.MockTransport(lambda request: response)
    with httpx.Client(transport=transport) as client:
        if method == "GET":
            client.get(HOST + INTERACTIONS + "/int_1")
        else:
            client.post(HOST + INTERACTIONS, json={"model": "gemini-fx", "input": "hi"})


def _assert_interaction(record: dict[str, Any]) -> None:
    assert record["gen_ai.request.model"] == "gemini-fx"
    assert record["gen_ai.response.model"] == "gemini-fx-001"
    assert record["gen_ai.usage.input_tokens"] == 7
    assert record["gen_ai.usage.output_tokens"] == 8  # output 3 + thoughts 5
    assert record["nova.usage"] == {
        "input_tokens": 7, "output_tokens": 3, "cached_tokens": 2, "reasoning_tokens": 5,
        "total_tokens": 19, "extra": {"tool_use_prompt_tokens": 4},
    }


@pytest.mark.parametrize("streamed", [False, True])
def test_an_interaction_reports_its_model_and_usage(capsule: Path, streamed: bool) -> None:
    _interact(*_interaction_reply(streamed=streamed))
    _assert_interaction(_record(capsule))


def test_an_interaction_stream_cut_before_its_end_has_no_counts(capsule: Path) -> None:
    _interact(*_interaction_reply(streamed=True, completed=False))
    record = _record(capsule)
    assert record["gen_ai.response.model"] == "gemini-fx-001"
    assert record["nova.usage"] == {}


@pytest.mark.parametrize(
    ("status", "counted"), [("requires_action", True), ("in_progress", False)])
def test_a_status_update_carries_the_usage_once_the_interaction_stops(
    capsule: Path, status: str, counted: bool,
) -> None:
    body = b"".join(_sse(
        {"event_type": "interaction.created", "interaction": _interaction("in_progress")},
        {"event_type": "interaction.status_update", "interaction_id": "int_1",
         "status": status, "usage": INTERACTION_USAGE},
    ))
    _interact("text/event-stream", body)
    record = _record(capsule)
    if counted:
        _assert_interaction(record)
    else:
        assert record["nova.usage"] == {}


def test_an_interaction_still_running_has_no_counts(capsule: Path) -> None:
    running = _interaction("in_progress", usage={"total_input_tokens": 7})
    _interact("application/json", json.dumps(running).encode())
    assert _record(capsule)["nova.usage"] == {}


def test_reading_an_interaction_back_does_not_count_it_again(capsule: Path) -> None:
    _interact(*_interaction_reply(streamed=False), method="GET")
    record = _record(capsule)
    assert record["gen_ai.response.model"] == "gemini-fx-001"
    assert record["nova.usage"] == {}
    assert "gen_ai.usage.input_tokens" not in record


# A cancel call replies with the Interaction resource. The API reference does not say
# whether its ``usage`` repeats what the call that ran the interaction already reported.
VERTEX_INTERACTIONS = ("https://us-central1-aiplatform.googleapis.com/v1beta1/projects/p/"
                       "locations/us-central1/interactions")
CANCEL_URLS = (HOST + INTERACTIONS + "/int_1/cancel", VERTEX_INTERACTIONS + "/int_1:cancel")
USAGE_NOT_RECORDED = "io.novafabric.usage_not_recorded"


def _send(url: str, reply: dict[str, Any]) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=reply))
    with httpx.Client(transport=transport) as client:
        client.post(url)


@pytest.mark.parametrize("url", CANCEL_URLS)
@pytest.mark.parametrize("status", ["cancelled", "completed"])
def test_a_cancel_reply_counts_no_tokens_and_says_so(
    capsule: Path, url: str, status: str,
) -> None:
    _send(url, _interaction(status, usage=INTERACTION_USAGE))
    record = _record(capsule)
    assert record["gen_ai.response.model"] == "gemini-fx-001"
    assert record["nova.usage"] == {}
    assert "gen_ai.usage.input_tokens" not in record
    assert "gen_ai.usage.output_tokens" not in record
    assert "cancel" in record["extensions"][USAGE_NOT_RECORDED]


def test_a_cancel_path_written_another_way_counts_no_tokens(capsule: Path) -> None:
    """An encoded or doubled slash before ``cancel``, and the trailing-slash form."""
    tails = ("/int_1/cancel/", "/int_1%2Fcancel", "/int_1%2fcancel/", "/int_1//cancel",
             "/int_1/%2F/cancel", "/a%2Fb/cancel")
    for tail in tails:
        _send(HOST + INTERACTIONS + tail, _interaction(usage=INTERACTION_USAGE))
    records = _records(capsule)
    assert not any("gen_ai.usage.input_tokens" in r for r in records)
    assert len(records) == len(tails)
    assert all(USAGE_NOT_RECORDED in r["extensions"] for r in records)


def test_a_path_that_is_not_a_cancel_keeps_its_usage(capsule: Path) -> None:
    tails = ("", "/", "/cancel", "//cancel", "/int_1%2Fcancelled", "/int_1%2Fcancel%2Fx",
             "/int_1cancel", "/int_1%20cancel")
    for tail in tails:
        _send(HOST + INTERACTIONS + tail, _interaction(usage=INTERACTION_USAGE))
    records = _records(capsule)
    assert [r["gen_ai.usage.input_tokens"] for r in records] == [7] * len(tails)
    assert not any(USAGE_NOT_RECORDED in r["extensions"] for r in records)


@pytest.mark.parametrize("tail", [
    "/int_1/cancel?alt=json", "/int_1/cancel/?alt=json", "/int_1%2Fcancel?alt=json",
    "/int_1//cancel?alt=json",
])
def test_the_api_proxy_reads_a_cancel_path_with_a_query(tmp_path: Path, tail: str) -> None:
    body = json.dumps(_interaction("cancelled", usage=INTERACTION_USAGE)).encode()
    writer = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=HOST,
                     writer=writer, parent_span_id="0" * 16)
    response = MagicMock(
        status_code=200, content=body, headers={"content-type": "application/json"})
    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(
            method="POST", path=INTERACTIONS + tail, headers={}, body=b"")
    record = _record(writer.capsule_dir)
    assert "gen_ai.usage.input_tokens" not in record
    assert "cancel" in record["extensions"][USAGE_NOT_RECORDED]


def test_cancelling_a_finished_interaction_counts_it_once(capsule: Path) -> None:
    _interact(*_interaction_reply(streamed=False))
    _send(CANCEL_URLS[0], _interaction(usage=INTERACTION_USAGE))
    lines = (capsule / "model-calls.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    assert [r.get("gen_ai.usage.input_tokens") for r in records] == [7, None]
    assert [USAGE_NOT_RECORDED in r["extensions"] for r in records] == [False, True]


def test_a_cancel_reply_without_usage_leaves_nothing_out(capsule: Path) -> None:
    _send(CANCEL_URLS[0], _interaction("cancelled"))
    assert USAGE_NOT_RECORDED not in _record(capsule)["extensions"]


def test_a_call_that_ends_cancelled_keeps_its_own_usage(capsule: Path) -> None:
    """Cancelled from elsewhere while it ran: this reply is the only one of that call."""
    _interact("application/json", json.dumps(
        _interaction("cancelled", usage=INTERACTION_USAGE)).encode())
    record = _record(capsule)
    _assert_interaction(record)
    assert USAGE_NOT_RECORDED not in record["extensions"]


def test_the_api_proxy_counts_no_tokens_of_a_cancel_reply(tmp_path: Path) -> None:
    body = json.dumps(_interaction("cancelled", usage=INTERACTION_USAGE)).encode()
    writer = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=HOST,
                     writer=writer, parent_span_id="0" * 16)
    response = MagicMock(
        status_code=200, content=body, headers={"content-type": "application/json"})
    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(
            method="POST", path=INTERACTIONS + "/int_1/cancel", headers={}, body=b"")
    record = _record(writer.capsule_dir)
    assert record["nova.usage"] == {}
    assert "gen_ai.usage.input_tokens" not in record
    assert "cancel" in record["extensions"][USAGE_NOT_RECORDED]


@pytest.mark.parametrize("streamed", [False, True])
def test_the_api_proxy_reads_an_interaction(tmp_path: Path, streamed: bool) -> None:
    content_type, body = _interaction_reply(streamed=streamed)
    writer = CapsuleWriter(run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX", base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=HOST,
                     writer=writer, parent_span_id="0" * 16)
    response = MagicMock(status_code=200, content=body, headers={"content-type": content_type})
    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(
            method="POST", path=INTERACTIONS, headers={},
            body=json.dumps({"model": "gemini-fx", "input": "hi"}).encode())
    _assert_interaction(_record(writer.capsule_dir))


@pytest.mark.parametrize("rates", [{}, {"reasoning": 20}])
def test_a_reply_that_only_thought_is_priced_once(rates: dict[str, float]) -> None:
    entry = PricingEntry.model_validate({
        "model_id": "gemini-fx", "currency": "USD",
        "pricing": {k: {"amount": v} for k, v in {"input": 1, "output": 10, **rates}.items()},
    })
    catalog = MergedCatalog(
        entries={"gemini-fx": (entry,)}, layers={"gemini-fx": "explicit"}, digest="x",
        warnings=())
    record = {
        "gen_ai.system": "gcp.gemini", "gen_ai.request.model": "gemini-fx",
        "gen_ai.usage.input_tokens": 1000, "gen_ai.usage.output_tokens": 300,
        "nova.usage": {"input_tokens": 1000, "reasoning_tokens": 300, "total_tokens": 1300},
    }
    cost = cost_for_model_call_record(record, catalog)
    assert cost is not None
    assert cost["amount"] == pytest.approx((1000 * 1 + 300 * rates.get("reasoning", 10)) / 1000)
    assert charge_gaps(record, entry) == ([], [])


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
