"""Comparing a replayed model request with the recorded one."""

from __future__ import annotations

import json
from typing import Any

from novafabric.replay._fidelity import model_request_check
from novafabric.replay._request_compare import (
    compare_request,
    describe_difference,
    mark_rewritten,
    masked_sides,
    rewritten_at_capture,
)

SECRET = "sk-" + "a1B2" * 12


def _record(content: Any = "hi", model: str = "gpt-4o") -> dict[str, Any]:
    return {
        "gen_ai.request.model": model,
        "gen_ai.request.messages": [{"role": "user", "content": content}],
    }


def _request(content: Any = "hi", model: str = "gpt-4o") -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": content}]}


def test_the_same_request_has_no_differing_field() -> None:
    assert compare_request(_record(), _request()) == []


def test_changed_messages_and_model_are_named() -> None:
    assert compare_request(_record(), _request("bye")) == ["messages"]
    assert compare_request(_record(), _request(model="gpt-5")) == ["model"]


def test_unset_and_empty_fields_do_not_differ() -> None:
    sent = {"role": "assistant", "content": "ok", "refusal": None, "annotations": []}
    record = {"gen_ai.request.messages": [{"role": "assistant", "content": "ok"}]}
    assert compare_request(record, {"messages": [sent]}) == []


def test_a_secret_redacted_in_the_capsule_equals_the_raw_value() -> None:
    from novafabric.capture.secrets import redact_json_strings

    recorded = redact_json_strings(_record(f"key {SECRET}"))
    assert recorded != _record(f"key {SECRET}")
    assert compare_request(recorded, _request(f"key {SECRET}")) == []


def test_what_cannot_be_compared_is_none_never_equal() -> None:
    assert compare_request({"gen_ai.request.messages": []}, _request()) is None
    assert compare_request(_record(), {"input": "hi"}) is None
    assert compare_request(_record(), {"messages": iter([])}) is None
    media = [{"type": "image_url", "media": {"sha256": "x"}}]
    assert compare_request(_record(media), _request(media)) is None


def _event(outcome: str, **extra: Any) -> dict[str, Any]:
    return {
        "event": "model_request", "outcome": outcome, "surface": "openai.chat",
        "call_index": 0, "model_call_id": "m1", **extra,
    }


def test_the_check_is_true_only_when_every_request_was_compared() -> None:
    assert model_request_check([_event("matched")]).equal is True
    assert model_request_check([]).equal is None
    assert model_request_check([_event("matched"), _event("not_checked")]).equal is None
    differing = model_request_check(
        [_event("mismatched", fields=["messages"]), _event("not_checked")]
    )
    assert differing.equal is False
    assert (differing.recorded, differing.replayed) == (1, 0)
    assert "openai.chat#1:m1 (messages)" in str(differing.note)


def test_a_system_prompt_recorded_as_a_message_is_compared_with_the_system_argument() -> None:
    """Capture that records Anthropic's top-level ``system`` writes it as a
    leading message; one that does not leaves it uncompared."""
    user = {"role": "user", "content": "hi"}
    recorded = {"gen_ai.request.messages": [{"role": "system", "content": "be brief"}, user]}
    sent = {"messages": [user], "system": "be brief"}
    assert compare_request(recorded, sent) == []
    assert compare_request(recorded, {**sent, "system": "be long"}) == ["messages"]
    assert compare_request(recorded, {"messages": [user]}) == ["messages"]
    assert compare_request({"gen_ai.request.messages": [user]}, sent) == []


# ── failing on a changed request (issue #697) ────────────────────────────────

GENERATE = "ollama.generate"
RESPONSES = "openai.responses"


def _messages(*messages: dict[str, Any]) -> dict[str, Any]:
    return {"gen_ai.request.messages": list(messages)}


def test_a_responses_input_is_read_as_capture_records_it() -> None:
    record = _messages(
        {"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}
    )
    sent: dict[str, Any] = {"input": "hi", "instructions": "be brief"}
    assert compare_request(record, sent, RESPONSES) == []
    assert compare_request(record, {**sent, "input": "bye"}, RESPONSES) == ["messages"]
    assert compare_request(record, {**sent, "instructions": "x"}, RESPONSES) == ["messages"]
    # A one-shot input is left for the SDK to consume.
    items = iter([{"role": "user", "content": "hi"}])
    assert compare_request(record, {"input": items}, RESPONSES) is None
    assert next(items) == {"role": "user", "content": "hi"}


def test_an_ollama_generate_body_is_read_as_capture_records_it() -> None:
    from novafabric.capture.hooks._ollama import request_body
    from novafabric.capture.hooks._otel_genai import extract_request_attributes

    body = {"model": "m", "system": "be brief", "prompt": "hi"}
    record = extract_request_attributes(request_body(body, GENERATE), gen_ai_system="ollama")
    assert compare_request(record, body, GENERATE) == []
    assert compare_request(record, {**body, "prompt": "bye"}, GENERATE) == ["messages"]
    assert compare_request(record, {**body, "system": "x"}, GENERATE) == ["messages"]
    assert compare_request(record, {**body, "model": "n"}, GENERATE) == ["model"]


def test_an_earlier_reply_is_compared_on_what_replay_serves_of_it() -> None:
    served = {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "f", "arguments": '{"a": 1}'}}],
    }
    original = {
        **served, "reasoning_content": "hm", "audio": {"id": "x"}, "refusal": "no",
        "tool_calls": [{"id": "c1", "type": "function", "index": 0,
                        "function": {"name": "f", "arguments": '{"a":1}'}}],
    }
    record = _messages(original)
    assert compare_request(record, {"messages": [served]}) == []
    other = {**served, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "f", "arguments": '{"a": 2}'}}
    ]}
    assert compare_request(record, {"messages": [other]}) == ["messages"]


def test_reply_blocks_replay_does_not_serve_are_left_out_of_both_sides() -> None:
    record = _messages({"role": "assistant", "content": [
        {"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "a"},
        {"type": "text", "text": "b"},
    ]})
    served = {"role": "assistant", "content": [{"type": "text", "text": "a b"}]}
    assert compare_request(record, {"messages": [served]}) == []
    changed = {"role": "assistant", "content": [{"type": "text", "text": "a c"}]}
    assert compare_request(record, {"messages": [changed]}) == ["messages"]


def test_bedrock_blocks_and_user_content_are_compared_whole() -> None:
    for role in ("assistant", "user"):
        record = _messages({"role": role, "content": [{"text": "a"}, {"toolUse": {"n": 1}}]})
        sent = {"role": role, "content": [{"text": "a"}, {"toolUse": {"n": 2}}]}
        assert compare_request(record, {"messages": [sent]}) == ["messages"]


def test_a_record_with_a_pii_token_is_not_compared_as_rewritten() -> None:
    token = "[NFPII:v1:EMAIL:sha256:" + "a" * 64 + ":" + "b" * 24 + ":cafe]"
    assert rewritten_at_capture(_record(f"write {token}")) == (True, False)
    assert rewritten_at_capture(_record()) == (False, False)


def test_masker_findings_name_the_record_and_side_that_were_rewritten() -> None:
    lines = "".join(json.dumps({"model_call_id": f"m{n}"}) + "\n" for n in (1, 2, 3))
    proof = {
        "masker_findings": [
            {"target_ref": "model-calls.jsonl#L1 gen_ai.request.messages[0].content"},
            {"target_ref": "model-calls.jsonl#L2 gen_ai.response.choices[0].message.content"},
            {"target_ref": "model-calls.jsonl#L2 endpoint"},
            {"target_ref": "tool-calls.jsonl#L1 result"},
            {"target_ref": "model-calls.jsonl#L99 gen_ai.request.model"},
        ],
        "masker_errors": [{"target_ref": "model-calls.jsonl#L3"}],
    }
    sides = masked_sides(lines, proof)
    assert sides == {
        "m1": {"request"}, "m2": {"response"}, "m3": {"request", "response"},
    }
    (marked,) = mark_rewritten([{"model_call_id": "m2"}], sides)
    assert rewritten_at_capture(marked) == (False, True)


def test_the_difference_is_described_without_any_message_value() -> None:
    record = _record("the secret plan alpha", model="gpt-4o")
    sent = _request("the secret plan omega", model="gpt-5")
    text = describe_difference(record, sent, "openai", ["model", "messages"])
    assert "'gpt-4o'" in text and "'gpt-5'" in text
    assert "message 1 (user) content differs" in text
    assert "recorded 21 characters, sent 21, first difference at character 17" in text
    assert "secret" not in text and "omega" not in text

    longer = {"messages": [*_request()["messages"], {"role": "my secret role", "content": "x"}]}
    text = describe_difference(_record(), longer, "openai", ["messages"])
    assert "1 message(s) recorded, 2 sent" in text
    assert "secret" not in text


def test_a_check_that_decides_the_verdict_is_not_advisory() -> None:
    enforced = model_request_check([_event("not_checked")], enforced=True)
    assert enforced.equal is None and "advisory" not in enforced.as_dict()
    # With no served request there is nothing to require.
    assert model_request_check([], enforced=True).as_dict()["advisory"] is True
