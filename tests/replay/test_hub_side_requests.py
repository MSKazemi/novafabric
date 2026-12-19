"""The Hugging Face client's background registry fetch in a mocked replay.

A 2.x ``huggingface_hub`` client asks the Hub, anonymously and at most once a day, which AI
agent harnesses exist (``GET /api/agent-harnesses``); it swallows any error. Mocked replay
answers it locally with a 404 -- no connection, whatever the policy -- and reports it as an
informational ``side_requests_unserved`` entry: not a divergence, the status unchanged.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from novafabric.capture.hooks._url_registry import load_url_registry
from novafabric.replay._contract import ReplayEventLog, read_events, summarize
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._hub_lookup import HUB_SIDE_REQUEST_TARGET

REGISTRY = "https://huggingface.co/api/agent-harnesses"


def _hf_record() -> dict[str, Any]:
    """A Hugging Face model call as capture records it (the capsule is then an HF one)."""
    return {
        "model_call_id": "m-hf",
        "gen_ai.system": "huggingface",
        "gen_ai.response.choices": [],
        "status": "success",
        "endpoint": "https://router.huggingface.co/v1/chat/completions",
        "extensions": {"io.novafabric.record_role": "logical"},
    }


def _dispatcher(tmp_path: Path, policy: str, records: list[dict[str, Any]] | None = None) -> Any:
    log = tmp_path / "events.jsonl"
    dispatcher = MockModelDispatcher(
        [_hf_record()] if records is None else records,
        divergence_policy=policy,
        events=ReplayEventLog(log),
    )
    dispatcher._registry = load_url_registry()
    dispatcher.log_path = log  # type: ignore[attr-defined]
    return dispatcher


def _serve(dispatcher: Any, url: str, method: str = "GET") -> Any:
    request = httpx.Request(method, url)
    target = dispatcher.transport_target(request)
    if target is None:
        return None
    return dispatcher.transport_answer("httpx", target, request, b"", asynchronous=False)


@pytest.mark.parametrize("policy", ["fail", "warn"])
def test_the_registry_fetch_is_answered_locally_with_a_404_under_either_policy(
    tmp_path: Path, policy: str
) -> None:
    dispatcher = _dispatcher(tmp_path, policy)
    request = httpx.Request("GET", REGISTRY)
    assert dispatcher.transport_target(request) == HUB_SIDE_REQUEST_TARGET
    response = _serve(dispatcher, REGISTRY)
    assert response is not None and response.status_code == 404
    response.read()
    assert b"mocked replay" in response.content  # says why, in the body
    events = [e for e in read_events(dispatcher.log_path) if e["event"] == "side_request_unserved"]
    assert [(e["method"], e["host"], e["path"], e["status"]) for e in events] == [
        ("GET", "huggingface.co:443", "/api/agent-harnesses", 404)
    ]
    assert not [e for e in read_events(dispatcher.log_path) if e["event"] == "divergence"]


@pytest.mark.parametrize(
    "method_url",
    [
        ("POST", REGISTRY),
        ("GET", "https://huggingface.co/api/models/acme/tiny"),
        ("GET", "https://example.com/api/agent-harnesses"),
        ("GET", "https://huggingface.co.attacker.example/api/agent-harnesses"),
    ],
)
def test_only_that_one_request_is_answered_locally(
    tmp_path: Path, method_url: tuple[str, str]
) -> None:
    dispatcher = _dispatcher(tmp_path, "fail")
    request = httpx.Request(*method_url)
    assert dispatcher.transport_target(request) != HUB_SIDE_REQUEST_TARGET
    assert not [e for e in read_events(dispatcher.log_path) if e["event"] == "side_request_unserved"]


def test_a_capsule_without_a_hugging_face_call_leaves_the_request_alone(tmp_path: Path) -> None:
    """The rule is for a replay of a Hugging Face run, as the model-lookup refusal is."""
    dispatcher = _dispatcher(tmp_path, "fail", records=[])
    assert dispatcher.transport_target(httpx.Request("GET", REGISTRY)) is None


def test_a_request_replay_already_handled_above_the_seam_is_not_answered_twice(
    tmp_path: Path,
) -> None:
    from novafabric.replay._client_transport import handled_upstream

    dispatcher = _dispatcher(tmp_path, "fail")
    with handled_upstream():
        assert dispatcher.transport_target(httpx.Request("GET", REGISTRY)) is None


def _summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    report = summarize([], [], events, divergence_policy="fail", substitute_tools=True)
    return report.as_dict()


def _event(path: str = "/api/agent-harnesses", status: int = 404) -> dict[str, Any]:
    return {"event": "side_request_unserved", "method": "GET", "host": "huggingface.co:443",
            "path": path, "status": status}


def test_the_report_lists_the_side_request_and_counts_it_without_a_divergence() -> None:
    contract = _summary([_event(), _event()])
    assert contract["side_requests_unserved"] == [{
        "method": "GET", "host": "huggingface.co:443", "path": "/api/agent-harnesses",
        "status": 404, "count": 2,
    }]
    assert contract["divergences"] == []  # informational: the replay is not failed by it
    assert contract["network_connections_unserved"] == 0  # no connection was made


def test_the_report_has_no_key_when_there_was_no_side_request() -> None:
    assert "side_requests_unserved" not in _summary([])


def test_the_listing_is_bounded() -> None:
    contract = _summary([_event(path=f"/api/agent-harnesses?{i}") for i in range(60)])
    assert len(contract["side_requests_unserved"]) == 20
    assert contract["side_requests_unserved_not_listed"] == 40


def test_the_new_report_keys_validate_against_the_packaged_schema() -> None:
    import json

    import jsonschema

    import novafabric

    schema = json.loads(
        (Path(novafabric.__file__).parent / "schemas" / "replay-result.schema.json").read_text()
    )["properties"]["replay_contract"]
    contract = _summary([_event(path=f"/api/agent-harnesses?{i}") for i in range(25)])
    assert "side_requests_unserved" in contract
    jsonschema.validate(contract, schema)
    bad = {**contract, "side_requests_unserved": [{"method": "GET"}]}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, schema)
