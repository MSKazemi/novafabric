"""The generic-wire match key leaves out every credential parameter, by key version.

A version 1 key (``v`` of ``io.novafabric.wire.request``) knew a short list of names, so a
rotated ``password`` or ``client_secret`` in the query stopped a recorded call from
matching, and the stored digest covered the credential. Version 2 uses the shared list.
The replay computes the live key by the version the recording names.

``fixtures/wire-match-key/v1.model-calls.jsonl`` was written by the capture hook as it was
before version 2: ``?api_key=placeholder&alt=json`` with body ``{"q": 1}``, then
``?password=placeholder&alt=json`` with body ``{"q": 2}``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from novafabric.capture._url_params import CREDENTIAL_PARAMS, NESTED_CREDENTIAL_PARAMS
from novafabric.capture.hooks._wire_body import WIRE_REQUEST_EXT, WIRE_RESPONSE_EXT, request_key
from novafabric.diff._wire import wire_request_view
from novafabric.replay._contract import ReplayEventLog, read_events
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._errors import ReplayDivergenceError
from novafabric.replay._wire_serve import request_mismatch

URL = "https://api.mistral.ai/v1/chat/completions"
V1_FIXTURE = Path(__file__).parents[1] / "fixtures" / "wire-match-key" / "v1.model-calls.jsonl"


def _digest(query: str, body: bytes = b'{"q":1}') -> str:
    return str(request_key("POST", f"{URL}?{query}", body)["digest"])


def _record(name: str, query: str, answer: str) -> dict[str, Any]:
    body = json.dumps({"answer": answer})
    return {
        "model_call_id": name,
        "gen_ai.system": "mistral",
        "gen_ai.response.choices": [],
        "status": "success",
        "endpoint": URL,
        "extensions": {
            "io.novafabric.record_role": "logical",
            "io.novafabric.api_surface": "generic-wire",
            WIRE_REQUEST_EXT: request_key("POST", f"{URL}?{query}", b'{"q":1}'),
            WIRE_RESPONSE_EXT: {
                "v": 1, "status": 200, "reason": "OK",
                "headers": [["content-type", "application/json"]],
                "streamed": False, "complete": True, "bytes": len(body), "chunks": [body],
            },
        },
    }


def _replay(
    records: list[dict[str, Any]], requests: list[tuple[str, dict[str, Any]]], events: Path
) -> list[str]:
    """The answers a strict mocked replay serves; the transport itself must never run."""

    def live(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"the request went live: {request.url.path}")

    dispatcher = MockModelDispatcher(
        records, divergence_policy="fail", events=ReplayEventLog(events)
    )
    dispatcher.install()
    try:
        with httpx.Client(transport=httpx.MockTransport(live)) as client:
            return [
                client.post(f"{URL}?{query}", json=body).json()["answer"]
                for query, body in requests
            ]
    finally:
        dispatcher.uninstall()


# ── what the key leaves out ──────────────────────────────────────────────────


@pytest.mark.parametrize("name", [n for n in CREDENTIAL_PARAMS if n != "code"])
def test_a_rotated_credential_keeps_the_key(name: str) -> None:
    assert _digest(f"{name}=one&alt=json") == _digest(f"{name.upper()}=two&alt=json")
    assert _digest(f"{name}=one&alt=json") == _digest("alt=json")


@pytest.mark.parametrize("name", NESTED_CREDENTIAL_PARAMS)
@pytest.mark.parametrize("shape", ["user[{}]", "user%5B{}%5D", "{}[]", "a[b][{}][0]"])
def test_a_rotated_nested_credential_keeps_the_key(name: str, shape: str) -> None:
    nested = shape.format(name)
    assert _digest(f"{nested}=one&alt=json") == _digest(f"{nested}=two&alt=json")


@pytest.mark.parametrize("name", [
    "code", "filter[code]", "filter[key]", "password_filter[status]", "max_tokens", "alt",
])
def test_a_plain_parameter_stays_in_the_key(name: str) -> None:
    assert _digest(f"{name}=one") != _digest(f"{name}=two")


@pytest.mark.parametrize("name", [
    "page[token]", "page%5Btoken%5D", "Page[Token]", "page[token][]", "filter[page][token]",
    "next_page[token]", "pagination[token]", "paging[token]", "next[token]", "prev[token]",
    "previous[token]", "cursor[token]", "continuation[token]", "page[cursor]",
    "page[next_token]", "page_token", "next_token", "continuation_token", "cursor",
])
def test_a_pagination_cursor_stays_in_the_key(name: str) -> None:
    assert _digest(f"{name}=one") != _digest(f"{name}=two")
    one, two = (
        request_key("POST", f"{URL}?{name}={v}", b"", version=1)["digest"] for v in ("one", "two")
    )
    assert one != two  # as in version 1


def test_strict_replay_refuses_another_page(tmp_path: Path) -> None:
    records = [_record("m1", "page[token]=first", "page 1")]
    assert _replay(records, [("page[token]=first", {"q": 1})], tmp_path / "a") == ["page 1"]
    with pytest.raises(ReplayDivergenceError):
        _replay(records, [("page[token]=second", {"q": 1})], tmp_path / "b")


def test_the_top_level_key_parameter_stays_out_as_before() -> None:
    assert _digest("key=one") == _digest("key=two")


def test_a_new_record_names_version_2_and_keeps_the_digest_of_a_plain_query() -> None:
    """An older NovaFabric ignores ``v``, so a plain request must keep its digest."""
    new = request_key("POST", f"{URL}?alt=json&key=k", b'{"q":1}')
    old = request_key("POST", f"{URL}?alt=json&key=k", b'{"q":1}', version=1)
    assert (new["v"], old["v"]) == (2, 1)
    assert new["digest"] == old["digest"]


def test_the_names_of_version_2_are_frozen() -> None:
    """A changed shared list changes the digests of capsules already recorded.

    If this fails, do not only update the value: add a match-key version that uses the
    new list and keep the old names for version 2, as version 1 does. (Updating the value
    alone is right only while no release has written version 2.)"""
    names = "\n".join(sorted(CREDENTIAL_PARAMS)) + "\n\n" + "\n".join(
        sorted(NESTED_CREDENTIAL_PARAMS)
    )
    assert hashlib.sha256(names.encode()).hexdigest() == (
        "54c4c812ab27c7892ad3a2c6757625ae03117bd2efb38ddb172acb23f42c6a9f"
    )


# ── recordings made before version 2 ─────────────────────────────────────────


def _v1_records() -> list[dict[str, Any]]:
    return [json.loads(line) for line in V1_FIXTURE.read_text().splitlines()]


def test_a_version_1_recording_still_replays(tmp_path: Path) -> None:
    answers = _replay(
        _v1_records(),
        [("alt=json&api_key=rotated", {"q": 1}), ("alt=json&password=placeholder", {"q": 2})],
        tmp_path / "events.jsonl",
    )
    assert answers == ["recorded 1", "recorded 2"]


def test_a_version_1_recording_keeps_its_own_rule() -> None:
    """Its digest covers the password, so another one differs, as when it was recorded."""
    record = _v1_records()[1]
    differs = request_mismatch(
        record, method="POST", url=f"{URL}?password=other&alt=json", body=b'{"q":2}',
        system="mistral",
    )
    assert differs is not None and differs["differs"] == ["digest"]
    del record["extensions"][WIRE_REQUEST_EXT]["v"]  # no version named: version 1
    assert request_mismatch(
        record, method="POST", url=f"{URL}?password=placeholder&alt=json", body=b'{"q":2}',
        system="mistral",
    ) is None


@pytest.mark.parametrize("version", [3, 0, "2", True, None, [2]])
def test_a_recording_of_an_unknown_version_never_matches(version: Any, tmp_path: Path) -> None:
    record = _record("m1", "alt=json", "one")
    record["extensions"][WIRE_REQUEST_EXT]["v"] = version
    differs = request_mismatch(
        record, method="POST", url=f"{URL}?alt=json", body=b'{"q":1}', system="mistral"
    )
    assert differs is not None and differs["differs"] == ["key_version"]
    events = tmp_path / "events.jsonl"
    with pytest.raises(ReplayDivergenceError, match="key_version differs"):
        _replay([record], [("alt=json", {"q": 1})], events)
    assert "wire_request_mismatch" in json.dumps(read_events(events))


# ── calls that now share a key ───────────────────────────────────────────────


def test_calls_that_differ_only_in_a_credential_are_served_in_recorded_order(
    tmp_path: Path,
) -> None:
    records = [_record("m1", "password=a", "one"), _record("m2", "password=b", "two")]
    keys = [r["extensions"][WIRE_REQUEST_EXT] for r in records]
    assert keys[0] == keys[1]
    requests = [("password=x", {"q": 1}), ("password=y", {"q": 1})]
    assert _replay(records, requests, tmp_path / "two.jsonl") == ["one", "two"]
    # One record per request: a third call is refused, never answered twice.
    with pytest.raises(ReplayDivergenceError):
        _replay(records, [*requests, requests[0]], tmp_path / "three.jsonl")


# ── diff ─────────────────────────────────────────────────────────────────────


def test_diff_does_not_report_the_key_version_as_a_changed_request() -> None:
    old, new = _record("m1", "alt=json", "one"), _record("m1", "alt=json", "one")
    old["extensions"][WIRE_REQUEST_EXT] = request_key(
        "POST", f"{URL}?alt=json", b'{"q":1}', version=1
    )
    assert wire_request_view(old) == wire_request_view(new)
    other = _record("m1", "alt=sse", "one")
    assert wire_request_view(other) != wire_request_view(new)
