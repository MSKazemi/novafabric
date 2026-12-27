"""A request that equals another record is never "only the time changed", and calls
made in parallel that differ only in a date are not reported faithful with swapped replies."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._contract import ReplayEventLog, read_events
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._fidelity import _served_identity_check
from novafabric.replay._request_compare import RecordedRequests
from novafabric.replay._served_answer import served_answer

_runner = CliRunner()


def _record(
    prompt: str, reply: str, *, ident: str, start: int = 0, end: int = 9
) -> dict[str, Any]:
    return {
        "schema_version": "0.1.0",
        "model_call_id": ident,
        "started_at": f"2026-12-01T00:00:{start:02d}.000000Z",
        "finished_at": f"2026-12-01T00:00:{end:02d}.000000Z",
        "status": "success",
        "gen_ai.system": "openai",
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "m",
        "gen_ai.request.messages": [{"role": "user", "content": prompt}],
        "gen_ai.response.choices": [{
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": reply},
        }],
    }


def _sent(prompt: str) -> dict[str, Any]:
    return {"model": "m", "messages": [{"role": "user", "content": prompt}]}


def _events(
    tmp_path: Path, records: list[dict[str, Any]], prompts: list[str | dict[str, Any]],
    *, allow_changes: bool = False,
) -> list[dict[str, Any]]:
    log = tmp_path / "events.jsonl"
    dispatcher = MockModelDispatcher(records, events=ReplayEventLog(log))
    # A replayed process gets this from the engine's environment.
    dispatcher._request_changes_diverge = not allow_changes
    for idx, prompt in enumerate(prompts):
        sent = prompt if isinstance(prompt, dict) else _sent(prompt)
        dispatcher._check_request("openai", idx, records[idx], sent)
    return [e for e in read_events(log) if e.get("event") in ("model_request", "divergence")]


def _outcomes(events: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    return [
        (e["outcome"], bool(e.get("ambiguous")))
        for e in events if e["event"] == "model_request"
    ]


def test_a_request_that_equals_another_record_is_a_mismatch(tmp_path: Path) -> None:
    records = [  # written as they finished: the second call first
        _record("revenue for 2026-12-02", "two", ident="b", start=1, end=2),
        _record("revenue for 2026-12-01", "one", ident="a", start=0, end=5),
    ]
    events = _events(
        tmp_path, records, ["revenue for 2026-12-01", "revenue for 2026-12-02"]
    )
    assert _outcomes(events) == [("mismatched", True), ("mismatched", True)]
    divergences = [e for e in events if e["event"] == "divergence"]
    assert [d["kind"] for d in divergences] == ["model_request_mismatch"] * 2
    assert "equals another recorded one" in divergences[0]["message"]


def test_parallel_calls_whose_dates_all_moved_are_ambiguous(tmp_path: Path) -> None:
    records = [
        _record("revenue for 2026-12-02", "two", ident="b", start=1, end=2),
        _record("revenue for 2026-12-01", "one", ident="a", start=0, end=5),
    ]
    events = _events(
        tmp_path, records, ["revenue for 2027-01-01", "revenue for 2027-01-02"]
    )
    assert _outcomes(events) == [("time_only", True), ("time_only", True)]
    check = _served_identity_check(events)
    assert check is not None and check.equal is None


def test_a_prompt_that_holds_the_current_time_is_still_time_only(tmp_path: Path) -> None:
    records = [_record("it is 2026-12-01T10:00:00Z, report", "ok", ident="a")]
    events = _events(tmp_path, records, ["it is 2027-01-05T08:30:00Z, report"])
    assert _outcomes(events) == [("time_only", False)]
    assert _served_identity_check(events) is None


def test_time_only_calls_made_one_after_another_are_not_ambiguous(tmp_path: Path) -> None:
    records = [
        _record("status at 10:00", "up", ident="a", start=0, end=1),
        _record("status at 10:05", "down", ident="b", start=2, end=3),
    ]
    events = _events(tmp_path, records, ["status at 11:00", "status at 11:05"])
    assert _outcomes(events) == [("time_only", False), ("time_only", False)]


def test_rolling_times_with_identical_replies_stay_time_only(tmp_path: Path) -> None:
    records = [
        _record("status at 10:00:01", "ok", ident="a", start=0, end=1),
        _record("status at 10:00:02", "ok", ident="b", start=2, end=3),
    ]
    # The first request reads as the second record does, which answered the same.
    events = _events(tmp_path, records, ["status at 10:00:02", "status at 10:00:03"])
    assert _outcomes(events) == [("time_only", False), ("time_only", False)]
    assert [e for e in events if e["event"] == "divergence"] == []


def test_the_same_request_in_flight_twice_with_two_answers_is_ambiguous(
    tmp_path: Path,
) -> None:
    records = [
        _record("pick one", "two", ident="b", start=1, end=2),
        _record("pick one", "one", ident="a", start=0, end=5),
    ]
    events = _events(tmp_path, records, ["pick one", "pick one"])
    assert _outcomes(events) == [("matched", True), ("matched", True)]
    check = _served_identity_check(events)
    assert check is not None and check.equal is None


def test_the_same_request_one_after_another_is_not_ambiguous(tmp_path: Path) -> None:
    records = [
        _record("pick one", "one", ident="a", start=0, end=1),
        _record("pick one", "two", ident="b", start=2, end=3),
    ]
    events = _events(tmp_path, records, ["pick one", "pick one"])
    assert _outcomes(events) == [("matched", False), ("matched", False)]


@pytest.mark.parametrize(("sent", "ambiguous"), [((1.0, 0.0), False), ((0.0, 1.0), True)])
def test_a_recorded_temperature_tells_two_calls_apart(
    tmp_path: Path, sent: tuple[float, float], ambiguous: bool
) -> None:
    records = [
        _record("pick one", "hot", ident="b", start=1, end=2),
        _record("pick one", "cold", ident="a", start=0, end=5),
    ]
    records[0]["gen_ai.request.temperature"] = 1.0
    records[1]["gen_ai.request.temperature"] = 0.0
    events = _events(
        tmp_path, records, [{**_sent("pick one"), "temperature": t} for t in sent]
    )
    assert _outcomes(events) == [("matched", ambiguous), ("matched", ambiguous)]


def _with(path: str, value: Any) -> dict[str, Any]:
    record = _record("p", "same", ident="a")
    message = record["gen_ai.response.choices"][0]["message"]
    if path.startswith("message."):
        message[path.removeprefix("message.")] = value
    elif path.startswith("io.novafabric."):
        record["extensions"] = {path: value}
    else:
        record[path] = value
    return record


def _call(ident: str, argument: str) -> list[dict[str, Any]]:
    return [{"id": ident, "name": "get", "arguments": {"id": argument}}]


def _failed(request: str) -> dict[str, Any]:
    return {
        "request_id": request, "body": {"request_id": request, "code": "busy"},
        "message": f"busy (request {request})",
    }


@pytest.mark.parametrize(("path", "one", "other"), [
    ("io.novafabric.refusal", "no to A", "no to B"),
    ("io.novafabric.ollama.thinking", "about A", "about B"),
    ("io.novafabric.content_blocks",
     [{"at": 0, "block": {"type": "thinking", "thinking": "A"}}],
     [{"at": 0, "block": {"type": "thinking", "thinking": "B"}}]),
    ("io.novafabric.provider_finish_reasons", ["end_turn"], ["max_tokens"]),
    ("io.novafabric.added_later", "A", "B"),
    ("message.tool_calls", _call("call_aaaaaa", "customer-1"),
     _call("call_bbbbbb", "customer-2")),
])
def test_what_replay_serves_tells_two_answers_apart(
    path: str, one: Any, other: Any
) -> None:
    assert served_answer(_with(path, one)) != served_answer(_with(path, other))


@pytest.mark.parametrize(("path", "one", "other"), [
    ("gen_ai.response.id", "chatcmpl-000001", "chatcmpl-000002"),
    ("duration_ms", 10, 20),
    ("nova.streaming", {"streamed": True, "chunk_count": 2, "first_token_ms": 5},
     {"streamed": True, "chunk_count": 2, "first_token_ms": 9}),
    ("io.novafabric.ollama.final",
     {"total_duration": 1, "created_at": "a", "done_reason": "stop"},
     {"total_duration": 2, "created_at": "b", "done_reason": "stop"}),
    ("io.novafabric.sdk_error", _failed("req_aaaaaa"), _failed("req_bbbbbb")),
    ("message.tool_calls", _call("call_aaaaaa", "customer-1"),
     _call("call_bbbbbb", "customer-1")),
])
def test_what_every_call_has_of_its_own_does_not(path: str, one: Any, other: Any) -> None:
    assert served_answer(_with(path, one)) == served_answer(_with(path, other))


@pytest.mark.parametrize(("then", "now"), [
    ("2026-12-01", "2027-01-05"),
    ("2026-12-01T10:00:00.123456+01:00", "2027-01-05T08:30:11Z"),
    ("10:00", "17:45"),
])
def test_identical_parallel_requests_whose_time_moved_are_ambiguous(
    tmp_path: Path, then: str, now: str
) -> None:
    records = [
        _record(f"it is {then}. Joke", "two", ident="b", start=1, end=2),
        _record(f"it is {then}. Joke", "one", ident="a", start=0, end=5),
    ]
    events = _events(tmp_path, records, [f"it is {now}. Joke"] * 2)
    assert _outcomes(events) == [("time_only", True), ("time_only", True)]
    check = _served_identity_check(events)
    assert check is not None and check.equal is None


@pytest.mark.parametrize(("start", "ambiguous"), [(1, True), (6, False)])
def test_an_allowed_change_does_not_say_which_parallel_answer_is_a_calls_own(
    tmp_path: Path, start: int, ambiguous: bool
) -> None:
    records = [
        _record("job 1f0c joke", "two", ident="b", start=start, end=start + 1),
        _record("job 77aa joke", "one", ident="a", start=0, end=5),
    ]
    events = _events(
        tmp_path, records, ["job 93de joke", "job 04bb joke"], allow_changes=True
    )
    assert _outcomes(events) == [("mismatched", ambiguous)] * 2


def test_a_long_fan_out_of_one_request_is_flagged_throughout(tmp_path: Path) -> None:
    records = [
        _record("it is 2026-12-01. Joke", str(n), ident=str(n), start=0, end=9)
        for n in range(500)
    ]
    events = _events(tmp_path, records, ["it is 2027-01-05. Joke"] * 500)
    assert _outcomes(events) == [("time_only", True)] * 500


@pytest.mark.parametrize("allow_changes", [False, True])
def test_calls_made_one_after_another_may_read_like_an_earlier_record(
    tmp_path: Path, allow_changes: bool
) -> None:
    records = [
        _record(f"tickets of 2026-12-{day}", f"of the {day}th", ident=str(day),
                start=2 * n, end=2 * n + 1)
        for n, day in enumerate((26, 25, 24))
    ]
    events = _events(
        tmp_path, records, [f"tickets of 2026-12-{day}" for day in (27, 26, 25)],
        allow_changes=allow_changes,
    )
    assert _outcomes(events) == [("time_only", False)] * 3
    assert [e for e in events if e["event"] == "divergence"] == []
    assert _served_identity_check(events) is None


def test_two_calls_bridged_by_a_third_can_trade_places(tmp_path: Path) -> None:
    records = [  # the first call started first and finished last
        _record("report for 2026-12-02", "two", ident="b", start=1, end=2),
        _record("report for 2026-12-01", "one", ident="c", start=3, end=4),
        _record("summarise", "all", ident="a", start=0, end=9),
    ]
    events = _events(
        tmp_path, records,
        ["summarise", "report for 2026-12-02", "report for 2026-12-01"],
    )
    assert [outcome for outcome, _ in _outcomes(events)] == ["mismatched"] * 3


def test_the_lookup_reads_the_model_and_the_system_argument() -> None:
    record = _record("hi on 2026-12-01", "r", ident="a")
    record["gen_ai.request.messages"].insert(0, {"role": "system", "content": "be brief"})
    index = RecordedRequests([record], "openai")
    sent = {**_sent("hi on 2026-12-01"), "system": "be brief"}
    equal, alike = index.lookup(sent)
    assert (index.members(equal), index.members(alike)) == ([0], [0])
    assert index.lookup({**sent, "model": "other"}) == ((), ())


_AGENT = r'''
import asyncio, json, os
import httpx, openai

DAYS = ["2026-12-01", "2026-12-02"]
PHASE = os.environ["PHASE"]


async def handler(request):
    if PHASE != "capture":
        raise RuntimeError("network reached during replay")
    day = json.loads(request.content)["messages"][-1]["content"].split()[-1]
    await asyncio.sleep(0.5 if day == DAYS[0] else 0.0)
    return httpx.Response(200, json={
        "id": "c", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "revenue of " + day}}]})


async def main():
    client = openai.AsyncOpenAI(
        api_key="not-a-key", base_url="http://model.invalid/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    replies = await asyncio.gather(*[
        client.chat.completions.create(
            model="m", messages=[{"role": "user", "content": f"Report revenue for {d}"}])
        for d in DAYS])
    # The same bytes whichever call got which: only the matching can tell.
    print("\n".join(sorted(r.choices[0].message.content for r in replies)))


asyncio.run(main())
'''


def test_a_parallel_fan_out_keyed_by_date_is_not_faithful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("openai")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(_AGENT)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    monkeypatch.setenv("PHASE", "capture")
    captured = _runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    assert captured.exit_code == 0, captured.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    monkeypatch.setenv("PHASE", "replay")

    result = _runner.invoke(
        app, ["replay", str(capsule), "-o", str(replays), "--require-faithful"]
    )

    (made,) = list(replays.iterdir())
    report = yaml.safe_load((made / "replay_result.yaml").read_text())
    assert result.exit_code == 4, (result.output, report)
    assert report["status"] == "failure"
    assert report["fidelity"]["verdict"] == "diverged", report["fidelity"]
    kinds = [d["kind"] for d in report["replay_contract"]["divergences"]]
    assert kinds == ["model_request_mismatch"] * 2


_SAME_PROMPT_AGENT = r'''
import asyncio, json, os
import httpx, openai

PHASE, DAY, SENT = os.environ["PHASE"], os.environ["DAY"], []


async def handler(request):
    if PHASE != "capture":
        raise RuntimeError("network reached during replay")
    SENT.append(None)
    n = len(SENT)
    await asyncio.sleep(0.5 if n == 1 else 0.0)
    return httpx.Response(200, json={
        "id": "c%d" % n, "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "joke %d" % n}}]})


async def main():
    client = openai.AsyncOpenAI(
        api_key="not-a-key", base_url="http://model.invalid/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    async def ask(caller):
        reply = await client.chat.completions.create(
            model="m", messages=[{"role": "user", "content": f"Today is {DAY}. Joke"}])
        return f"{caller}: {reply.choices[0].message.content}"

    # Printed in call order: at replay each caller's line says what it was given.
    print("\n".join(await asyncio.gather(ask("first"), ask("second"))))


asyncio.run(main())
'''


@pytest.mark.parametrize("day", ["2026-12-01", "2027-01-05"])
def test_identical_parallel_calls_are_not_faithful_today_or_a_day_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, day: str
) -> None:
    pytest.importorskip("openai")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(_SAME_PROMPT_AGENT)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    monkeypatch.setenv("PHASE", "capture")
    monkeypatch.setenv("DAY", "2026-12-01")
    captured = _runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    assert captured.exit_code == 0, captured.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    monkeypatch.setenv("PHASE", "replay")
    monkeypatch.setenv("DAY", day)

    result = _runner.invoke(
        app, ["replay", str(capsule), "-o", str(replays), "--require-faithful"]
    )

    assert result.exit_code == 4, result.output
    said = " ".join(result.output.split())  # the console wraps long lines
    assert said.count("may have been given another call") == 1
