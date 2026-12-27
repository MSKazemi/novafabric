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
    tmp_path: Path, records: list[dict[str, Any]], prompts: list[str]
) -> list[dict[str, Any]]:
    log = tmp_path / "events.jsonl"
    dispatcher = MockModelDispatcher(records, events=ReplayEventLog(log))
    for idx, prompt in enumerate(prompts):
        dispatcher._check_request("openai", idx, records[idx], _sent(prompt))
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


def test_the_lookup_reads_the_model_and_the_system_argument() -> None:
    record = _record("hi on 2026-12-01", "r", ident="a")
    record["gen_ai.request.messages"].insert(0, {"role": "system", "content": "be brief"})
    index = RecordedRequests([record], "openai")
    sent = {**_sent("hi on 2026-12-01"), "system": "be brief"}
    assert index.lookup(sent) == ([0], [0])
    assert index.lookup({**sent, "model": "other"}) == ([], [])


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
