"""Replies swapped between calls made in parallel fail the replay; overlapping in time
alone does not."""

from __future__ import annotations

import itertools
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._contract import ReplayEventLog, read_events
from novafabric.replay._dispatcher import MockModelDispatcher
from novafabric.replay._fidelity import _served_identity_check, model_request_check
from novafabric.replay._served_answer import served_answer

_runner = CliRunner()


def _at(second: float) -> str:
    return f"2026-12-01T00:00:{second:09.6f}Z"


def _record(
    prompt: str, reply: str, *, ident: str, start: float = 0, end: float = 9
) -> dict[str, Any]:
    return {
        "schema_version": "0.1.0",
        "model_call_id": ident,
        "started_at": _at(start),
        "finished_at": _at(end),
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
    log.unlink(missing_ok=True)
    dispatcher = MockModelDispatcher(records, events=ReplayEventLog(log))
    # A replayed process gets this from the engine's environment.
    dispatcher._request_changes_diverge = not allow_changes
    for idx, prompt in enumerate(prompts):
        sent = prompt if isinstance(prompt, dict) else _sent(prompt)
        dispatcher._check_request("openai", idx, records[idx], sent)
    return [
        e for e in read_events(log)
        if e.get("event") in ("model_request", "model_request_swapped", "divergence")
    ]


def _outcomes(events: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    return [
        (e["outcome"], bool(e.get("swapped")))
        for e in events if e["event"] == "model_request"
    ]


def _divergences(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e["event"] == "divergence"]


#: Written as they finished: the second call first.
_SWAPPED = [
    _record("revenue for 2026-12-02", "two", ident="b", start=1, end=2),
    _record("revenue for 2026-12-01", "one", ident="a", start=0, end=5),
]
_AS_CAPTURED = ["revenue for 2026-12-01", "revenue for 2026-12-02"]


def test_swapped_parallel_replies_are_a_mismatch(tmp_path: Path) -> None:
    events = _events(tmp_path, _SWAPPED, _AS_CAPTURED)
    assert _outcomes(events) == [("mismatched", True)] * 2
    divergences = _divergences(events)
    assert [d["kind"] for d in divergences] == ["model_request_mismatch"] * 2
    assert "their replies appear swapped" in divergences[0]["message"]


def test_where_changes_are_allowed_a_swap_is_still_not_faithful(tmp_path: Path) -> None:
    events = _events(tmp_path, _SWAPPED, _AS_CAPTURED, allow_changes=True)
    assert _divergences(events) == []
    check = _served_identity_check(events)
    assert check is not None and check.equal is None


@pytest.mark.parametrize("allow_changes", [False, True])
@pytest.mark.parametrize("spans", [
    # A stream the loop left open is recorded when the next call drops it.
    [(0.0, 1.01), (1.0, 2.01), (2.0, 2.5)],
    # Each call starts before the one before it ends, and they finish in order.
    [(0.0, 2.0), (1.0, 3.0), (2.0, 4.0)],
    # One after another.
    [(0.0, 1.0), (2.0, 3.0), (4.0, 5.0)],
])
def test_a_loop_that_finishes_in_order_may_read_like_an_earlier_record(
    tmp_path: Path, spans: list[tuple[float, float]], allow_changes: bool
) -> None:
    records = [
        _record(f"tickets of 2026-12-{day}", f"of the {day}th", ident=str(day),
                start=start, end=end)
        for day, (start, end) in zip((26, 25, 24), spans, strict=True)
    ]
    # A day later each request is exactly that of the record before the one it is given.
    events = _events(
        tmp_path, records, [f"tickets of 2026-12-{day}" for day in (27, 26, 25)],
        allow_changes=allow_changes,
    )
    assert _outcomes(events) == [("time_only", False)] * 3
    assert _divergences(events) == []
    assert _served_identity_check(events) is None


@pytest.mark.parametrize("count", [2, 3, 4])
def test_any_reordering_of_parallel_calls_is_reported(tmp_path: Path, count: int) -> None:
    """Calls made in order 0..n-1 and replayed with the requests they were captured with."""
    prompts = [f"job {chr(ord('a') + i)}" for i in range(count)]
    for finished in itertools.permutations(range(count)):
        records = [
            _record(prompts[i], f"reply {i}", ident=str(i), start=i, end=10 + position)
            for position, i in enumerate(finished)
        ]
        swapped = [flag for _, flag in _outcomes(_events(tmp_path, records, prompts))]
        assert any(swapped) == (finished != tuple(range(count))), finished


def test_swapped_calls_that_answered_the_same_are_not_reported(tmp_path: Path) -> None:
    records = [{**r, "gen_ai.response.choices": _SWAPPED[0]["gen_ai.response.choices"]}
               for r in _SWAPPED]
    events = _events(tmp_path, records, _AS_CAPTURED)
    assert _outcomes(events) == [("time_only", False)] * 2


_MOVED = ["revenue for 2027-01-01", "revenue for 2027-01-02"]


@pytest.mark.parametrize("allow_changes", [False, True])
def test_parallel_calls_whose_dates_all_moved_are_not_faithful(
    tmp_path: Path, allow_changes: bool
) -> None:
    """Which reply belongs to which call cannot be known, so nothing is called unequal."""
    events = _events(tmp_path, _SWAPPED, _MOVED, allow_changes=allow_changes)
    assert _outcomes(events) == [("time_only", False)] * 2
    assert _divergences(events) == []
    check = _served_identity_check(events)
    assert check is not None and check.equal is None
    assert "differ only in dates or times" in (check.note or "")


def test_one_moved_date_is_enough_where_calls_finished_out_of_order(tmp_path: Path) -> None:
    """The other call sends its recorded request: nothing says that all dates moved."""
    events = _events(tmp_path, _SWAPPED, ["revenue for 2027-01-01", "revenue for 2026-12-01"])
    assert _outcomes(events) == [("time_only", False), ("matched", False)]
    assert _divergences(events) == []
    check = _served_identity_check(events)
    assert check is not None and check.equal is None


def test_moved_dates_in_calls_that_finished_in_order_are_not_marked(tmp_path: Path) -> None:
    records = [
        _record("revenue for 2026-12-01", "one", ident="a", start=0, end=2),
        _record("revenue for 2026-12-02", "two", ident="b", start=1, end=5),
    ]
    events = _events(tmp_path, records, _MOVED)
    assert _outcomes(events) == [("time_only", False)] * 2
    assert _served_identity_check(events) is None


def test_calls_that_differ_in_more_than_dates_do_not_mark_each_other(tmp_path: Path) -> None:
    records = [
        _record("costs for 2026-12-02", "two", ident="b", start=1, end=2),
        _record("revenue for 2026-12-01", "one", ident="a", start=0, end=5),
    ]
    events = _events(tmp_path, records, ["costs for 2027-01-02", "revenue for 2027-01-01"])
    assert _served_identity_check(events) is None


def _in_order(*days: int) -> list[dict[str, Any]]:
    return [
        _record(f"revenue for 2026-12-0{day}", f"of {day}", ident=str(day),
                start=2 * position, end=2 * position + 1)
        for position, day in enumerate(days)
    ]


@pytest.mark.parametrize("sent", [(2, 1), (2, 3, 1), (3, 1, 2), (1, 3, 2)])
def test_requests_sent_in_another_order_are_a_mismatch_however_they_finished(
    tmp_path: Path, sent: tuple[int, ...]
) -> None:
    records = _in_order(*sorted(sent))
    events = _events(tmp_path, records, [f"revenue for 2026-12-0{day}" for day in sent])
    moved = sum(1 for position, day in enumerate(sent) if day != position + 1)
    assert [d["kind"] for d in _divergences(events)] == ["model_request_mismatch"] * moved
    check = _served_identity_check(events)
    assert check is not None and check.equal is None
    counted = model_request_check(events)
    assert (counted.equal, counted.recorded, counted.replayed) == (
        False, len(sent), len(sent) - moved
    )
    assert "time values only" not in (counted.note or "")


def test_reordered_requests_that_were_answered_the_same_are_not_a_swap(
    tmp_path: Path,
) -> None:
    records = [{**r, "gen_ai.response.choices": _SWAPPED[0]["gen_ai.response.choices"]}
               for r in _in_order(1, 2)]
    events = _events(tmp_path, records, ["revenue for 2026-12-02", "revenue for 2026-12-01"])
    assert _outcomes(events) == [("time_only", False)] * 2
    assert _served_identity_check(events) is None


def test_identical_parallel_requests_are_not_evidence(tmp_path: Path) -> None:
    records = [
        _record("pick one", "two", ident="b", start=1, end=2),
        _record("pick one", "one", ident="a", start=0, end=5),
    ]
    events = _events(tmp_path, records, ["pick one", "pick one"])
    assert _outcomes(events) == [("matched", False)] * 2


@pytest.mark.parametrize("missing", ["gen_ai.request.messages"])
def test_records_without_the_evidence_replay_as_before(
    tmp_path: Path, missing: str
) -> None:
    records = [{k: v for k, v in r.items() if k != missing} for r in _SWAPPED]
    events = _events(tmp_path, records, _AS_CAPTURED)
    assert not any(flag for _, flag in _outcomes(events))


def test_exchanged_requests_need_no_start_times(tmp_path: Path) -> None:
    records = [{k: v for k, v in r.items() if k != "started_at"} for r in _SWAPPED]
    check = _served_identity_check(_events(tmp_path, records, _AS_CAPTURED))
    assert check is not None and check.equal is None


def test_another_models_record_is_not_an_exact_match(tmp_path: Path) -> None:
    records = [{**_SWAPPED[0]}, {**_SWAPPED[1], "gen_ai.request.model": "other"}]
    events = _events(tmp_path, records, _AS_CAPTURED)
    assert _outcomes(events)[0] == ("time_only", False)


def test_a_system_argument_is_part_of_the_exact_request(tmp_path: Path) -> None:
    records = [{**r} for r in _SWAPPED]
    for record in records:
        record["gen_ai.request.messages"] = [
            {"role": "system", "content": "be brief"}, *record["gen_ai.request.messages"]
        ]
    sent = [{**_sent(prompt), "system": "be brief"} for prompt in _AS_CAPTURED]
    events = _events(tmp_path, records, sent)
    assert _outcomes(events) == [("mismatched", True)] * 2


def test_a_prompt_that_holds_the_current_time_is_still_time_only(tmp_path: Path) -> None:
    records = [_record("it is 2026-12-01T10:00:00Z, report", "ok", ident="a")]
    events = _events(tmp_path, records, ["it is 2027-01-05T08:30:00Z, report"])
    assert _outcomes(events) == [("time_only", False)]
    assert _served_identity_check(events) is None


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


_AGENT = r'''
import asyncio, datetime, json, os
import httpx, openai

PHASE, SHAPE = os.environ["PHASE"], os.environ["SHAPE"]
TODAY = datetime.date.fromisoformat(os.environ["TODAY"])
BASE = "http://model.invalid/v1"


def prompt(i):
    return f"Report for {TODAY - datetime.timedelta(days=i)}"


def handler(request):
    if PHASE != "capture":
        raise RuntimeError("network reached during replay")
    body = json.loads(request.content)
    text = "about " + body["messages"][-1]["content"].split()[-1]
    if not body.get("stream"):
        return httpx.Response(200, json={
            "id": "c", "object": "chat.completion", "created": 1, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": text}}]})
    chunks = [{"delta": {"role": "assistant", "content": text}, "finish_reason": None},
              {"delta": {}, "finish_reason": "stop"}]
    sse = "".join(
        "data: " + json.dumps({"id": "c", "object": "chat.completion.chunk", "created": 1,
                               "model": "m", "choices": [{"index": 0, **c}]}) + "\n\n"
        for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)


async def slow(request):
    response = handler(request)
    first = SHAPE == "swap" and prompt(0) in request.content.decode()
    await asyncio.sleep(0.5 if first else 0.2)
    return response


def stream_loop():
    client = openai.OpenAI(
        api_key="not-a-key", base_url=BASE, max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    for i in range(3):
        # The stream is left open: the next call's assignment drops it.
        stream = client.chat.completions.create(
            model="m", messages=[{"role": "user", "content": prompt(i)}], stream=True)
        for chunk in stream:
            if chunk.choices[0].finish_reason:
                break
            print(chunk.choices[0].delta.content)
    stream.close()


async def in_flight():
    client = openai.AsyncOpenAI(
        api_key="not-a-key", base_url=BASE, max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(slow)))

    async def ask(i):
        reply = await client.chat.completions.create(
            model="m", messages=[{"role": "user", "content": prompt(i)}])
        return reply.choices[0].message.content

    if SHAPE == "swap":
        # The same bytes whichever call got which: only the matching can tell.
        print("\n".join(sorted(await asyncio.gather(ask(0), ask(1)))))
        return
    pending = []  # "prefetch": a call starts while the ones before it are in flight
    for i in range(5):
        pending.append(asyncio.create_task(ask(i)))
        await asyncio.sleep(0.05)
        if len(pending) > 2:
            print(await pending.pop(0))
    for task in pending:
        print(await task)


if SHAPE == "stream-loop":
    stream_loop()
else:
    asyncio.run(in_flight())
'''


@pytest.mark.parametrize(("shape", "day", "exit_code", "verdict"), [
    ("stream-loop", "2026-12-02", 0, "faithful"),
    ("prefetch", "2026-12-02", 0, "faithful"),
    ("swap", "2026-12-01", 4, "diverged"),
    ("swap", "2027-01-15", 4, "not_compared"),
])
def test_captured_overlapping_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str, day: str,
    exit_code: int, verdict: str,
) -> None:
    pytest.importorskip("openai")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(_AGENT)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    monkeypatch.setenv("SHAPE", shape)
    monkeypatch.setenv("PHASE", "capture")
    monkeypatch.setenv("TODAY", "2026-12-01")
    captured = _runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    assert captured.exit_code == 0, captured.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    monkeypatch.setenv("PHASE", "replay")
    monkeypatch.setenv("TODAY", day)

    result = _runner.invoke(
        app, ["replay", str(capsule), "-o", str(replays), "--require-faithful"]
    )

    (made,) = list(replays.iterdir())
    report = yaml.safe_load((made / "replay_result.yaml").read_text())
    assert result.exit_code == exit_code, (result.output, report)
    assert report["fidelity"]["verdict"] == verdict, report["fidelity"]
