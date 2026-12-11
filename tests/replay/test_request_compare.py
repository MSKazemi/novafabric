"""Issue #59: comparing a replayed model request with the recorded one."""

from __future__ import annotations

from typing import Any

from novafabric.replay._fidelity import model_request_check
from novafabric.replay._request_compare import compare_request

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
