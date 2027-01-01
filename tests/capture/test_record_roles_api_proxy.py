"""A call a captured client makes through ``nova api-proxy`` is one model call.

Both the client's hook and the proxy record it in the same capsule. The proxy's
record is classified as a transport record of the client's when the two hold the
same reply, and only then.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.capture.record_roles import (
    LOGICAL_CALL_ID_EXT,
    RECORD_ROLE_EXT,
    classify_model_calls,
    counts_whatever_else,
    logical_model_calls,
    role_projection,
)
from novafabric.replay._servability import classify, is_intercepted_unserved

MSGS = [{"role": "user", "content": "hi"}]
OLLAMA_FINAL = "io.novafabric.ollama.final"


def _at(second: float) -> str:
    return f"2027-01-01T00:00:{second:06.3f}+00:00"


def _record(
    cid: str, start: float, end: float, *, role: str | None = None, link: str | None = None,
    proxy: bool = False, reply: str | None = None, status: str = "success",
    system: str = "openai", ext: dict[str, Any] | None = None,
) -> dict[str, Any]:
    extensions: dict[str, Any] = dict(ext or {})
    if role:
        extensions[RECORD_ROLE_EXT] = role
        extensions[LOGICAL_CALL_ID_EXT] = link or cid
    if proxy:
        extensions["io.novafabric.capture_method"] = "api-proxy"
    record: dict[str, Any] = {
        "model_call_id": cid, "started_at": _at(start), "finished_at": _at(end),
        "status": status, "gen_ai.system": system, "gen_ai.request.model": "m",
        "gen_ai.request.messages": MSGS, "extensions": extensions,
    }
    if reply:
        record["gen_ai.response.id"] = reply
    if status == "success":
        record["gen_ai.response.choices"] = [
            {"index": 0, "message": {"role": "assistant", "content": "yes"},
             "finish_reason": "stop"}]
    return record


def _counted(records: list[dict[str, Any]]) -> list[str]:
    counted = [r["model_call_id"] for r in logical_model_calls(records)]
    slim = [role_projection(r) for r in records]
    assert [r.counts for r in classify_model_calls(slim)] == [
        r.counts for r in classify_model_calls(records)]
    return counted


def test_the_proxys_record_of_a_captured_call_is_its_transport() -> None:
    # A stream: the client is done before the proxy writes its record.
    records = [
        _record("proxy", 2, 9, proxy=True, reply="r1"),
        _record("sdk", 1, 8, role="logical", reply="r1"),
    ]
    assert _counted(records) == ["sdk"]
    assert classify_model_calls(records)[0].logical_call_id == "sdk"
    assert not counts_whatever_else(records[0])


def test_ollama_replies_are_matched_by_their_final_object() -> None:
    final = {OLLAMA_FINAL: {"created_at": "t-1", "total_duration": 7}}
    records = [
        # What the proxy's own HTTP client recorded, linked to the proxy's record.
        _record("wire", 2, 3, role="transport", link="proxy", system="ollama", ext=final),
        _record("proxy", 2, 3, proxy=True, system="ollama", ext=final),
        _record("client", 1, 4, role="logical", system="ollama", ext=final),
    ]
    assert _counted(records) == ["client"]
    assert {r.logical_call_id for r in classify_model_calls(records)} == {"client"}


def test_a_failed_attempt_the_client_retried_is_not_another_call() -> None:
    records = [
        _record("first", 2, 3, proxy=True, status="error"),
        _record("second", 4, 5, proxy=True, reply="r1"),
        _record("sdk", 1, 6, role="logical", reply="r1"),
    ]
    assert _counted(records) == ["sdk"]


def test_another_client_asking_the_same_still_counts() -> None:
    records = [
        _record("of-sdk", 2, 3, proxy=True, reply="r1"),
        _record("of-curl", 2, 3, proxy=True, reply="r2"),
        _record("failed-elsewhere", 7, 8, proxy=True, status="error"),
        _record("sdk", 1, 4, role="logical", reply="r1"),
    ]
    assert _counted(records) == ["of-curl", "failed-elsewhere", "sdk"]


@pytest.mark.parametrize("proxy, client", [
    ({"reply": None}, {"reply": None}),  # nothing names the reply
    ({"reply": "r1"}, {"reply": "r1", "start": 5}),  # the client's call had not begun
], ids=["no-reply-id", "outside-the-call"])
def test_what_cannot_be_matched_counts_twice_rather_than_not_at_all(
    proxy: dict[str, Any], client: dict[str, Any],
) -> None:
    records = [
        _record("proxy", 2, 3, proxy=True, reply=proxy["reply"]),
        _record("sdk", client.get("start", 1), 9, role="logical", reply=client["reply"]),
    ]
    assert _counted(records) == ["proxy", "sdk"]


def test_one_client_record_takes_one_proxy_record_of_a_repeated_reply() -> None:
    records = [
        _record("a", 2, 3, proxy=True, reply="same"),
        _record("b", 2, 3, proxy=True, reply="same"),
        _record("sdk", 1, 4, role="logical", reply="same"),
    ]
    assert len(_counted(records)) == 2


@pytest.mark.parametrize("system, expected", [
    ("openai", "not_servable"), ("anthropic", "not_servable"), ("ollama", "servable"),
])
def test_what_mocked_replay_can_serve_of_a_call_only_the_proxy_recorded(
    system: str, expected: str,
) -> None:
    ext = {"io.novafabric.api_surface": "ollama.chat"} if system == "ollama" else None
    record = _record("proxy", 1, 2, proxy=True, reply="r1", system=system, ext=ext)
    assert classify([record]) == [expected]
    assert not is_intercepted_unserved(record, [record])
