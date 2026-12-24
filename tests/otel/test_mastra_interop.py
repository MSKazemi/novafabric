"""OTLP traces from a real Mastra workflow.

The fixtures are the bytes ``@mastra/otel-exporter`` 1.6.5 (``@mastra/core`` 1.89.0,
Node 24) posted for a synthetic two-step workflow: one agent with a scripted model
and one tool, a suspend, a resume whose first attempt throws, and a retry. What
actually happened is counted by the workflow and its model server, not by the exporter.
Tests named ``test_limit_*`` pin what the capsule does not show.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from novafabric.otel.content_gate import MAX_NAME_CHARS
from novafabric.otel.genai_ingest import (
    OTLPIngestError,
    ingest_otlp_json,
    ingest_otlp_protobuf,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp" / "mastra"

#: Counted outside the exporter, for every one of the fixture runs.
ACTUAL = {"model_requests": 2, "tool_calls": 1, "approve_step_attempts": 3}


def _payload(name: str = "workflow-resume.json") -> dict:
    return json.loads((FIXTURES / name).read_text())


def _spans(payload: dict) -> list[dict]:
    return [s for rs in payload["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]


def _attrs(span: dict) -> dict:
    return {a["key"]: next(iter(a["value"].values())) for a in span.get("attributes", [])}


def _results() -> dict:
    return {
        "json": ingest_otlp_json(_payload()),
        "protobuf": ingest_otlp_protobuf((FIXTURES / "workflow-resume.pb").read_bytes()),
        "hidden": ingest_otlp_json(_payload("workflow-resume-hidden.json")),
    }


@pytest.mark.parametrize("encoding", ["json", "protobuf", "hidden"])
def test_model_and_tool_calls_match_what_actually_ran(encoding: str) -> None:
    result = _results()[encoding]
    assert len(result.model_calls) == ACTUAL["model_requests"]
    assert len(result.tool_calls) == ACTUAL["tool_calls"]
    assert [m["gen_ai.usage.input_tokens"] for m in result.model_calls] == [11, 11]
    assert result.tool_calls[0]["tool_name"] == "lookupOrder"
    assert result.agent is not None and result.agent["agent_name"] == "clerk"
    assert (result.spans_seen, result.unclassified_spans, result.skipped_spans) == (20, 16, 0)


def test_a_chat_span_that_names_its_agent_is_still_a_model_call() -> None:
    chat = next(s for s in _spans(_payload()) if s["name"].startswith("chat "))
    assert "gen_ai.agent.name" in _attrs(chat)
    result = ingest_otlp_json({"resourceSpans": [{"scopeSpans": [{"spans": [chat]}]}]})
    assert (len(result.model_calls), result.agent_span_count) == (1, 0)
    assert result.agent is not None and result.agent["agent_name"] == "clerk"


def test_an_agent_name_taken_from_a_model_call_is_cut_like_any_other_name() -> None:
    """The content gate cuts agent names to MAX_NAME_CHARS; this path must not bypass it."""
    chat = next(s for s in _spans(_payload()) if s["name"].startswith("chat "))
    for attribute in chat["attributes"]:
        if attribute["key"] == "gen_ai.agent.name":
            attribute["value"] = {"stringValue": "x" * (MAX_NAME_CHARS + 500)}
    result = ingest_otlp_json({"resourceSpans": [{"scopeSpans": [{"spans": [chat]}]}]})
    assert result.agent is not None
    assert len(result.agent["agent_name"]) == MAX_NAME_CHARS


def test_hidden_input_and_output_leave_no_content() -> None:
    result = _results()["hidden"]
    assert "CANARY" not in json.dumps([result.model_calls, result.tool_calls])


def test_by_default_prompts_answers_and_tool_payloads_are_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the capture-level opt-in, ingest keeps structure and withholds content."""
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    result = _results()["json"]
    stored = json.dumps([result.model_calls, result.tool_calls])
    for marker in ("CANARY-PROMPT", "CANARY-ANSWER", "CANARY-ARG", "CANARY-RESULT"):
        assert marker not in stored
    assert len(result.model_calls) == ACTUAL["model_requests"]
    assert "sk-CANARY" not in (FIXTURES / "workflow-resume.json").read_text()


def test_at_the_forensic_level_prompts_answers_and_tool_payloads_are_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Content the exporter sends is stored only on the opt-in. Turn it off at the source."""
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    result = _results()["json"]
    stored = json.dumps([result.model_calls, result.tool_calls])
    for marker in ("CANARY-PROMPT", "CANARY-ANSWER", "CANARY-ARG", "CANARY-RESULT"):
        assert marker in stored


def test_missing_parent_spans_do_not_change_the_calls() -> None:
    payload = _payload()
    for span in _spans(payload):
        span["parentSpanId"] = "00000000000000aa"
    result = ingest_otlp_json(payload)
    assert (len(result.model_calls), len(result.tool_calls)) == (2, 1)


def test_two_batches_add_up_to_the_whole() -> None:
    first, second = _payload(), _payload()
    for payload, keep in ((first, slice(0, 10)), (second, slice(10, None))):
        scope = payload["resourceSpans"][0]["scopeSpans"][0]
        scope["spans"] = scope["spans"][keep]
    parts = [ingest_otlp_json(p) for p in (first, second)]
    assert sum(len(r.model_calls) for r in parts) == 2
    assert sum(len(r.tool_calls) for r in parts) == 1


def test_an_export_whose_spans_are_all_delivered_twice_is_counted_once() -> None:
    payload = _payload()
    scope = payload["resourceSpans"][0]["scopeSpans"][0]
    scope["spans"] = scope["spans"] + copy.deepcopy(scope["spans"])
    result = ingest_otlp_json(payload)
    assert (len(result.model_calls), len(result.tool_calls)) == (2, 1)
    assert (result.spans_seen, result.spans_repeated) == (40, 20)
    assert result.status_reasons == ingest_otlp_json(_payload()).status_reasons


def test_limit_the_failed_attempt_is_nowhere_in_the_export() -> None:
    steps = [
        _attrs(s)["mastra.workflow_step.status"]
        for s in _spans(_payload())
        if s["name"] == "workflow_step approve"
    ]
    assert sorted(steps) == ["success", "suspended"]  # ran ACTUAL attempts: 3
    assert {s["status"]["code"] for s in _spans(_payload())} == {1}


def test_limit_suspend_and_resume_are_not_in_the_capsule_events() -> None:
    result = _results()["json"]
    events = json.dumps([result.model_calls, result.tool_calls])
    assert "workflow_step" not in events and "suspended" not in events


@pytest.mark.parametrize("data", [b"\x0a\xff\xff\xff", b"not protobuf at all"])
def test_malformed_protobuf_is_refused(data: bytes) -> None:
    with pytest.raises(OTLPIngestError):
        ingest_otlp_protobuf(data)
