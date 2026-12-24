"""What one OTLP request may cost ``nova serve``: no clock is read here.

A name is searched for secrets only up to a fixed length, nothing is decoded or
searched on the event loop, and the body stays counted while its write runs.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tests.serve.test_inflight_body_budget import KIB, _app, _Call  # noqa: E402

from novafabric.capture import secrets  # noqa: E402
from novafabric.otel import genai_ingest, logs_ingest  # noqa: E402
from novafabric.otel.content_gate import (
    MAX_REQUEST_NAME_CHARS,
    MAX_SCANNED_NAME_CHARS,
    bound_name,
)  # noqa: E402

TRACES = "/api/otlp/v1/traces"
LOGS = "/api/otlp/v1/logs"
LONG = "n" * (MAX_SCANNED_NAME_CHARS + 1)
WITHHELD = f"[withheld: {len(LONG)} characters]"
BUDGET = 10 * KIB


@pytest.fixture(autouse=True)
def _home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    monkeypatch.delenv("NOVA_OTLP_SPLIT_TRACES", raising=False)


@pytest.fixture
def scanned(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The length of every text searched for secrets by the rule pack's text entry."""
    lengths: list[int] = []
    real = secrets.redact_secrets_in_text

    def spy(text: str, strategy: str = "mask") -> str:
        lengths.append(len(text))
        return real(text, strategy)

    monkeypatch.setattr(secrets, "redact_secrets_in_text", spy)
    return lengths


def _span(number: int, attributes: dict[str, Any], name: str = "chat") -> dict[str, Any]:
    return {
        "name": name,
        "traceId": "a" * 32,
        "spanId": f"{number:016x}",
        "startTimeUnixNano": "1000000000",
        "endTimeUnixNano": "2000000000",
        "attributes": attributes,
    }


def _export(*spans: dict[str, Any], scope: str = "s") -> dict[str, Any]:
    block = {"scope": {"name": scope, "version": "1"}, "spans": list(spans)}
    return {"resourceSpans": [{"scopeSpans": [block]}]}


CHAT = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "m"}
TOOL = {"gen_ai.operation.name": "execute_tool"}
TARGET = "nemo_relay.start.data.target_name"


# ── 1. the length of what is searched ────────────────────────────────────────


def test_a_name_at_the_limit_is_searched_and_a_longer_one_is_not(scanned: list[int]) -> None:
    assert bound_name(LONG[1:]).startswith("nnn")
    assert scanned == [MAX_SCANNED_NAME_CHARS]
    assert bound_name(LONG) == WITHHELD
    assert scanned == [MAX_SCANNED_NAME_CHARS]


def test_no_name_of_a_trace_export_is_searched_beyond_the_limit(scanned: list[int]) -> None:
    rail = {"rail.stop": True, "rail.name": LONG, "rail.type": LONG, TARGET: LONG}

    result = genai_ingest.ingest_otlp_json(
        _export(
            _span(1, {**CHAT, "gen_ai.agent.name": LONG}),
            _span(2, {**TOOL, "gen_ai.tool.name": LONG}),
            _span(3, TOOL, name=LONG),
            _span(4, rail, name="guardrails.rail"),
            scope=LONG,
        )
    )

    assert max(scanned, default=0) <= MAX_SCANNED_NAME_CHARS
    assert result.agent is not None and result.agent["agent_name"] == WITHHELD
    assert [call["tool_name"] for call in result.tool_calls] == [WITHHELD, WITHHELD]
    (event,) = result.guardrail_events
    assert (event["guardrail_name"], event["category"]) == (WITHHELD, WITHHELD)
    assert event["details"]["target_name_withheld"] is True
    (producer,) = result.producers
    assert producer.startswith("[withheld: ")


def test_only_the_producers_that_are_listed_are_searched(scanned: list[int]) -> None:
    blocks = [
        _export(_span(n, CHAT), scope=f"scope-{n:03}")["resourceSpans"][0] for n in range(1, 101)
    ]

    result = genai_ingest.ingest_otlp_json({"resourceSpans": blocks})

    listed = genai_ingest.MAX_PRODUCERS - 1
    assert len(scanned) == listed
    assert result.producers[-1] == f"and {100 - listed} more"
    assert result.producers[0] == "scope-001@1"


def test_no_name_of_a_log_export_is_searched_beyond_the_limit(
    scanned: list[int], tmp_path: Path
) -> None:
    record = {
        "traceId": "a" * 32,
        "severityText": LONG,
        "eventName": LONG,
        "attributes": [{"key": LONG, "value": {"stringValue": "v"}}],
    }
    resource = {"attributes": [{"key": "service.name", "value": {"stringValue": LONG}}]}
    payload = {"resourceLogs": [{"resource": resource, "scopeLogs": [{"logRecords": [record]}]}]}

    logs_ingest.ingest_otlp_logs(
        logs_ingest.parse_otlp_logs_json(payload), tmp_path / "logs", store_body=False
    )

    assert max(scanned, default=0) <= MAX_SCANNED_NAME_CHARS
    (row,) = logs_ingest.read_log_records(tmp_path / "logs", trace_id="a" * 32)
    assert row["attribute_keys"] == [WITHHELD]
    assert (row["severity_text"], row["service_name"], row["event_name"]) == (WITHHELD,) * 3


def _long_names(count: int, prefix: str = "") -> list[str]:
    """Different names, each as long as a searched name may be."""
    return [f"{prefix}{n:06}".ljust(MAX_SCANNED_NAME_CHARS, "n") for n in range(count)]


#: Twice as many as fit in the total.
MANY = 2 * MAX_REQUEST_NAME_CHARS // MAX_SCANNED_NAME_CHARS


@pytest.mark.parametrize("split", [False, True])
def test_the_names_of_one_trace_request_are_searched_up_to_a_total(
    split: bool, scanned: list[int]
) -> None:
    spans = [
        {**_span(n, {**TOOL, "gen_ai.tool.name": name}), "traceId": f"{n % 4 + 1:032x}"}
        for n, name in enumerate(_long_names(MANY), 1)
    ]
    payload = _export(*spans)

    results = (
        genai_ingest.ingest_otlp_json_by_trace(payload)
        if split
        else [genai_ingest.ingest_otlp_json(payload)]
    )

    assert len(results) == (4 if split else 1)
    assert MAX_REQUEST_NAME_CHARS // 2 < sum(scanned) <= MAX_REQUEST_NAME_CHARS
    names = [call["tool_name"] for result in results for call in result.tool_calls]
    withheld = names.count(f"[withheld: {MAX_SCANNED_NAME_CHARS} characters]")
    assert len(names) == MANY and withheld >= MANY // 2
    assert sum(result.names_withheld for result in results) == withheld


def test_the_names_of_one_log_request_are_searched_up_to_a_total(
    scanned: list[int], tmp_path: Path
) -> None:
    records = [
        {"traceId": "a" * 32, "attributes": [{"key": name, "value": {"stringValue": "v"}}]}
        for name in _long_names(MANY)
    ]
    payload = {"resourceLogs": [{"scopeLogs": [{"logRecords": records}]}]}

    result = logs_ingest.ingest_otlp_logs(
        logs_ingest.parse_otlp_logs_json(payload), tmp_path / "logs", store_body=False
    )

    assert MAX_REQUEST_NAME_CHARS // 2 < sum(scanned) <= MAX_REQUEST_NAME_CHARS
    assert result.records_stored == MANY
    assert result.to_response()["names_withheld"] == MANY // 2


def test_a_name_that_repeats_is_searched_once(scanned: list[int]) -> None:
    """Thousands of calls of one tool do not use up the total."""
    (name,) = _long_names(1)

    result = genai_ingest.ingest_otlp_json(
        _export(*[_span(n, {**TOOL, "gen_ai.tool.name": name}) for n in range(1, 101)])
    )

    assert scanned.count(MAX_SCANNED_NAME_CHARS) == 1
    assert result.names_withheld == 0
    assert {call["tool_name"] for call in result.tool_calls} == {name[:255] + "…"}


def test_the_answer_and_the_manifest_say_how_many_names_were_withheld(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path), base_url="http://127.0.0.1:4321")
    headers = {"authorization": "Bearer " + "test-token-1234567890abcdef"}
    payload = _export(_span(1, {**TOOL, "gen_ai.tool.name": LONG}), _span(2, TOOL, name="t"))

    answer = client.post(TRACES, json=payload, headers=headers).json()
    plain = client.post(TRACES, json=_export(_span(3, TOOL)), headers=headers).json()

    assert answer["names_withheld"] == 1
    manifest = (tmp_path / "runs" / answer["capsule_id"] / "capsule.yaml").read_text()
    assert "otlp.names_withheld: '1'" in manifest
    assert "names_withheld" not in plain


# ── 2. not on the event loop ─────────────────────────────────────────────────


def _on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@pytest.mark.parametrize("split", [False, True])
def test_a_trace_request_is_decoded_and_searched_off_the_event_loop(
    split: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if split:
        monkeypatch.setenv("NOVA_OTLP_SPLIT_TRACES", "1")
    seen: dict[str, list[bool]] = {"decode": [], "search": []}
    parse, search = genai_ingest._parse_export, secrets.redact_secrets_in_text

    def spy_parse(payload: Any) -> Any:
        seen["decode"].append(_on_a_loop())
        return parse(payload)

    def spy_search(text: str, strategy: str = "mask") -> str:
        seen["search"].append(_on_a_loop())
        return search(text, strategy)

    monkeypatch.setattr(genai_ingest, "_parse_export", spy_parse)
    monkeypatch.setattr(secrets, "redact_secrets_in_text", spy_search)
    client = TestClient(_app(tmp_path), base_url="http://127.0.0.1:4321")
    headers = {"authorization": "Bearer " + "test-token-1234567890abcdef"}

    answer = client.post(TRACES, json=_export(_span(1, CHAT)), headers=headers)

    assert answer.status_code == 200, answer.text
    assert seen["decode"] == [False]
    assert seen["search"] and not any(seen["search"])


def test_a_body_that_is_not_an_export_is_still_a_400(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path), base_url="http://127.0.0.1:4321")
    headers = {"authorization": "Bearer " + "test-token-1234567890abcdef"}

    for body in (b"{", b"[]", b"\xff"):
        assert client.post(TRACES, content=body, headers=headers).status_code == 400


# ── 3. the body stays counted while its write runs, and no longer ────────────


class _Gate:
    """Holds a function in its worker thread until the test opens it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> None:
        self.entered = threading.Event()
        self.open = threading.Event()
        real = getattr(owner, name)

        def gated(*args: Any, **kwargs: Any) -> Any:
            self.entered.set()
            assert self.open.wait(20), "the test never opened the gate"
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, gated)

    async def reached(self) -> None:
        assert await asyncio.to_thread(self.entered.wait, 20), "the work never started"


def _padded(document: dict[str, Any], size: int) -> bytes:
    body = json.dumps(document).encode()
    return body + b" " * (size - len(body))


#: Where the work of a request can be when it is cancelled.
STAGES = [
    pytest.param(TRACES, genai_ingest, "_parse_export", id="traces-decode"),
    pytest.param(TRACES, genai_ingest, "write_ingest_capsule_finalized", id="traces-write"),
    pytest.param(LOGS, logs_ingest, "ingest_otlp_logs_body", id="logs"),
]


@pytest.mark.parametrize(("path", "owner", "name"), STAGES)
@pytest.mark.parametrize("cancel", [True, False], ids=["cancelled", "hung-up"])
def test_a_body_is_counted_until_its_work_has_ended(
    path: str, owner: Any, name: str, cancel: bool, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _Gate(monkeypatch, owner, name)
    document = _export(_span(1, CHAT)) if path == TRACES else {"resourceLogs": []}

    async def scenario() -> None:
        app = _app(tmp_path, budget=BUDGET)
        first = _Call(app, path)
        await first.feed(_padded(document, 8 * KIB))
        first._in.put_nowait({"type": "http.request", "body": b"", "more_body": False})
        await gate.reached()
        if cancel:
            first.task.cancel()
            await asyncio.wait({first.task}, timeout=20)
            assert first.task.done()
        else:
            first.hang_up()

        busy = await _Call(app, path, declared=4 * KIB).answered()
        assert busy.status == 503

        gate.open.set()
        for _ in range(2000):
            if (await _Call(app, path, declared=4 * KIB).finish(
                _padded(document, 4 * KIB)
            )).status == 200:
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the bytes were never given back")

    try:
        asyncio.run(scenario())
    finally:
        gate.open.set()
