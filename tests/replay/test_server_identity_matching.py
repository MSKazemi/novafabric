"""Mocked replay serves an MCP record only to a call on the server it names, and says so
when it cannot know which of two records is a call's own."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from _mocked_replay_agent import mcp_record
from typer.testing import CliRunner

from novafabric.capture.hooks._mcp import MCP_SESSION_EXT, MCPHook, _note_identity
from novafabric.cli.main import app
from novafabric.proxy import mcp_proxy
from novafabric.replay._contract import (
    ReplayEventLog,
    ToolCallMatcher,
    interceptable_tool_calls,
    read_events,
    summarize,
)
from novafabric.replay._dispatcher import MockToolDispatcher

_runner = CliRunner()


def _at(second: float) -> str:
    return f"2026-12-01T00:00:{second:09.6f}Z"


def _record(
    server: str | None, text: str, *, ident: str, start: float = 0.0, end: float = 1.0,
    tool: str = "status", args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    record = mcp_record(
        tool, args or {}, text, tool_call_id=ident,
        started_at=_at(start), finished_at=_at(end),
    )
    record["tool_provider"] = f"mcp://{server or 'unknown'}"
    record["mcp"]["server_name"] = server or "unknown"
    return record


def _text(match: Any) -> str:
    return str(match.record["result"]["content"][0]["text"])


# ── the server decides ───────────────────────────────────────────────────────


def test_a_call_gets_its_own_servers_record_when_they_finished_out_of_call_order() -> None:
    matcher = ToolCallMatcher([
        _record("staging", "of staging", ident="s", start=0.1, end=0.2),
        _record("prod", "of prod", ident="p", start=0.0, end=0.5),
    ])
    prod = matcher.match(None, "status", {}, server="prod")
    staging = matcher.match(None, "status", {}, server="staging")
    assert (_text(prod), _text(staging)) == ("of prod", "of staging")
    for match in (prod, staging):
        assert not match.server_unchecked


def test_another_servers_record_is_never_served() -> None:
    matcher = ToolCallMatcher([_record("staging", "of staging", ident="s")])
    match = matcher.match(None, "status", {}, server="prod")
    assert match.record is None
    assert match.reason == (
        "the tool was recorded with these arguments only on another MCP server"
    )
    assert matcher.consumed_count == 0


def test_a_record_that_names_no_server_still_replays_and_says_it_was_not_checked() -> None:
    matcher = ToolCallMatcher([
        _record(None, "one", ident="1", start=0, end=1),
        _record(None, "two", ident="2", start=2, end=3),
    ])
    first = matcher.match(None, "status", {}, server="prod")
    second = matcher.match(None, "status", {}, server="prod")
    assert (_text(first), _text(second)) == ("one", "two")
    for match in (first, second):
        assert match.server_unchecked


def test_without_a_live_name_any_servers_record_is_served_and_says_so() -> None:
    matcher = ToolCallMatcher([
        _record("prod", "of prod", ident="p", start=0, end=1),
        _record("staging", "of staging", ident="s", start=2, end=3),
    ])
    match = matcher.match(None, "status", {})
    assert _text(match) == "of prod"
    assert match.server_unchecked


def test_a_proxy_record_of_another_server_is_not_a_twin() -> None:
    hook = _record("prod", "x", ident="h", start=0, end=1)
    proxy = _record("staging", "y", ident="p", start=0.2, end=0.3)
    proxy["extensions"] = {"io.novafabric.capture_method": "proxy"}
    assert len(interceptable_tool_calls([hook, proxy])) == 2
    proxy["mcp"]["server_name"] = "prod"
    assert len(interceptable_tool_calls([hook, proxy])) == 1


def test_the_dispatcher_reports_unchecked_served_calls(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    from mcp.client.session import ClientSession

    records = [
        _record(None, "one", ident="1", start=0, end=1),
        _record(None, "two", ident="2", start=0, end=1),
    ]
    log = tmp_path / "events.jsonl"
    dispatcher = MockToolDispatcher(records, events=ReplayEventLog(log))
    dispatcher.install()
    try:
        session = object.__new__(ClientSession)
        asyncio.run(ClientSession.call_tool(session, "status", {}))
        asyncio.run(ClientSession.call_tool(session, "status", {}))
    finally:
        dispatcher.uninstall()
    events = read_events(log)
    report = summarize(
        [], records, events, divergence_policy="fail", substitute_tools=True
    ).as_dict()
    assert report["tool_calls_server_unchecked"] == 2


def test_two_live_servers_with_one_tool_name_each_get_their_own_result() -> None:
    pytest.importorskip("mcp")
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session as connect

    async def run() -> tuple[str, str, str]:
        async with connect(FastMCP("prod")) as prod, connect(FastMCP("staging")) as staging, \
                connect(FastMCP("other")) as other:
            a, b = await asyncio.gather(
                prod.call_tool("status", {}), staging.call_tool("status", {})
            )
            try:
                await other.call_tool("status", {})
            except Exception as exc:  # noqa: BLE001 -- the refusal is what is asserted
                return a.content[0].text, b.content[0].text, type(exc).__name__
            return a.content[0].text, b.content[0].text, "served"

    dispatcher = MockToolDispatcher([
        _record("staging", "of staging", ident="s", start=0.1, end=0.2),
        _record("prod", "of prod", ident="p", start=0.0, end=0.5),
    ])
    dispatcher.install()
    try:
        assert asyncio.run(run()) == ("of prod", "of staging", "ReplayToolUnmatchedError")
    finally:
        dispatcher.uninstall()


_AGENT = r'''
import asyncio, os
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session as connect


def server(name, delay):
    s = FastMCP(name)

    @s.tool()
    async def status() -> str:
        await asyncio.sleep(delay)
        return f"status of {name}"

    return s


async def main():
    async with connect(server("prod", 0.5)) as prod, connect(server("staging", 0.0)) as staging:
        a, b = await asyncio.gather(
            prod.call_tool("status", {}), staging.call_tool("status", {}))
        # The same bytes whichever call got which: only the matching can tell.
        print("".join(sorted([a.content[0].text, b.content[0].text])))
        with open("per-server.txt", "w") as out:
            out.write(f"{a.content[0].text}|{b.content[0].text}")


asyncio.run(main())
'''


def test_captured_parallel_calls_to_two_servers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(_AGENT)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    captured = _runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    assert captured.exit_code == 0, captured.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    records = [
        json.loads(line)
        for line in (capsule / "tool-calls.jsonl").read_text().splitlines()
    ]
    assert len(records) == 2

    result = _runner.invoke(
        app, ["replay", str(capsule), "-o", str(replays), "--require-faithful"]
    )

    (made,) = list(replays.iterdir())
    report = yaml.safe_load((made / "replay_result.yaml").read_text())
    assert result.exit_code == 0, (result.output, report)
    assert report["fidelity"]["verdict"] == "faithful", report["fidelity"]
    assert (tmp_path / "per-server.txt").read_text() == "status of prod|status of staging"


_GATEWAY = {"protocolVersion": "2025-06-18", "serverInfo": {"name": "gateway"}}
_DOWNSTREAM = {
    "content": [], "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "downstream"}},
}


def test_a_name_in_a_call_result_does_not_replace_the_sessions() -> None:
    """Replay sees the handshake and no recorded call's result."""

    class Session:
        pass

    session, bare = Session(), Session()
    _note_identity(session, _GATEWAY)
    _note_identity(session, _DOWNSTREAM)
    assert MCPHook._identity(session, "server_name", "downstream") == "gateway"

    _note_identity(bare, _DOWNSTREAM)
    assert MCPHook._server_attr(bare, "server_name", "") == ""
    assert MCPHook._identity(bare, "server_name") == "downstream"


def test_the_proxy_names_the_server_the_same_way() -> None:
    state, bare = mcp_proxy._ProxyState(), mcp_proxy._ProxyState()
    mcp_proxy._note_identity(state, _GATEWAY)
    mcp_proxy._note_identity(state, _DOWNSTREAM)
    assert mcp_proxy._record_identity(state, _DOWNSTREAM).name == "gateway"
    assert mcp_proxy._record_identity(bare, _DOWNSTREAM).name == "downstream"


# ── servers that identity cannot tell apart ──────────────────────────────────


@pytest.mark.parametrize(
    ("records_name", "live_name"),
    [("status-server", "status-server"), (None, None), (None, "prod"), ("prod", None)],
)
def test_calls_in_flight_together_with_different_results_are_marked_uncertain(
    records_name: str | None, live_name: str | None
) -> None:
    matcher = ToolCallMatcher([
        _record(records_name, "of one", ident="1", start=0.1, end=0.2),
        _record(records_name, "of other", ident="2", start=0.0, end=0.5),
    ])
    for _ in range(2):
        assert matcher.match(None, "status", {}, server=live_name).answer_uncertain


@pytest.mark.parametrize(
    "records",
    [
        # One after the other: the order of the calls decides.
        [("s", "one", 0.0, 1.0), ("s", "two", 2.0, 3.0)],
        # Together, with the same answer: either record says the same.
        [("s", "same", 0.0, 1.0), ("s", "same", 0.5, 1.5)],
        # Together, on servers with different names: each call has one candidate.
        [("s", "one", 0.0, 1.0), ("t", "two", 0.5, 1.5)],
    ],
)
def test_a_call_with_one_possible_answer_is_not_marked(
    records: list[tuple[str, str, float, float]],
) -> None:
    matcher = ToolCallMatcher([
        _record(server, text, ident=str(i), start=start, end=end)
        for i, (server, text, start, end) in enumerate(records)
    ])
    assert not matcher.match(None, "status", {}, server="s").answer_uncertain


def test_a_record_without_times_counts_as_in_flight_with_the_others() -> None:
    records = [
        _record("s", "one", ident="1", start=0, end=1),
        _record("s", "two", ident="2", start=2, end=3),
    ]
    del records[1]["started_at"]
    assert ToolCallMatcher(records).match(None, "status", {}, server="s").answer_uncertain


def test_calls_with_other_arguments_do_not_make_each_other_uncertain() -> None:
    matcher = ToolCallMatcher([
        _record("s", "one", ident="1", start=0, end=1, args={"q": 1}),
        _record("s", "two", ident="2", start=0, end=1, args={"q": 2}),
    ])
    assert not matcher.match(None, "status", {"q": 1}, server="s").answer_uncertain


_SAME_NAME_AGENT = _AGENT.replace(
    "server(\"staging\", 0.0)", "server(\"prod\", 0.0, \"other\")"
).replace(
    "def server(name, delay):", "def server(name, delay, says=None):"
).replace(
    "return f\"status of {name}\"", "return f\"status of {says or name}\""
).replace(
    "        with open(\"per-server.txt\", \"w\") as out:\n"
    "            out.write(f\"{a.content[0].text}|{b.content[0].text}\")\n",
    "",
)


def test_captured_parallel_calls_to_two_servers_of_one_name_are_not_faithful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(_SAME_NAME_AGENT)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    captured = _runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    assert captured.exit_code == 0, captured.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]

    result = _runner.invoke(
        app, ["replay", str(capsule), "-o", str(replays), "--require-faithful"]
    )

    (made,) = list(replays.iterdir())
    report = yaml.safe_load((made / "replay_result.yaml").read_text())
    assert result.exit_code != 0, (result.output, report)
    assert report["fidelity"]["verdict"] == "not_compared", report["fidelity"]
    assert report["replay_contract"]["tool_calls_answer_uncertain"] == 2
    (check,) = [
        c for c in report["fidelity"]["checks"] if c["name"] == "served_call_identity"
    ]
    assert check["equal"] is None
    assert "another MCP server" in check["note"]


# ── sequential calls made in another order ───────────────────────────────────


def _on(session: int | None, text: str, *, ident: str, at: float, server: str | None = "s") -> Any:
    record = _record(server, text, ident=ident, start=at, end=at + 0.5)
    if session is not None:
        record["extensions"] = {MCP_SESSION_EXT: session}
    return record


@pytest.mark.parametrize(
    ("records_name", "live_name"), [("s", "s"), (None, None), (None, "prod"), ("prod", None)]
)
def test_sequential_calls_made_in_another_order_are_marked_uncertain(
    records_name: str | None, live_name: str | None
) -> None:
    matcher = ToolCallMatcher([
        _on(1, "of one", ident="1", at=0, server=records_name),
        _on(2, "of other", ident="2", at=2, server=records_name),
    ])
    for session in (2, 1):  # the second connection calls first
        assert matcher.match(None, "status", {}, server=live_name, session=session).answer_uncertain


@pytest.mark.parametrize(
    ("records", "calls"),
    [
        # The recorded order.
        ([(1, "one"), (2, "two")], [1, 2]),
        # One connection, asked twice: nothing can be mistaken for another server.
        ([(1, "one"), (1, "two")], [2, 2]),
        # Another order, the same answer: either record says the same.
        ([(1, "same"), (2, "same")], [2, 1]),
        # A capsule that did not record the connection, as earlier releases wrote it.
        ([(None, "one"), (None, "two")], [2, 1]),
        # A live call whose session is not numbered.
        ([(1, "one"), (2, "two")], [None, None]),
    ],
)
def test_sequential_calls_that_nothing_contradicts_are_not_marked(
    records: list[tuple[int | None, str]], calls: list[int | None]
) -> None:
    matcher = ToolCallMatcher([
        _on(session, text, ident=str(i), at=2.0 * i) for i, (session, text) in enumerate(records)
    ])
    for session in calls:
        assert not matcher.match(None, "status", {}, server="s", session=session).answer_uncertain


def test_servers_with_their_own_names_are_not_marked_for_their_connection_numbers() -> None:
    matcher = ToolCallMatcher([
        _on(1, "of prod", ident="p", at=0, server="prod"),
        _on(2, "of staging", ident="s", at=2, server="staging"),
    ])
    match = matcher.match(None, "status", {}, server="prod", session=2)
    assert _text(match) == "of prod"
    assert not match.answer_uncertain


@pytest.mark.parametrize(
    ("answers", "twin", "uncertain"),
    [
        (("one", "two"), True, True),
        (("same", "same"), True, False),
        (("one", "two"), False, False),
    ],
)
def test_records_without_a_number_are_uncertain_while_two_connections_share_a_name(
    answers: tuple[str, str], twin: bool, uncertain: bool
) -> None:
    matcher = ToolCallMatcher([
        _on(None, text, ident=text + str(i), at=2.0 * i) for i, text in enumerate(answers)
    ])
    match = matcher.match(None, "status", {}, server="s", session=2, twin=twin)
    assert match.answer_uncertain is uncertain


@pytest.mark.parametrize(
    ("unnumbered", "twin", "uncertain"),
    [("two", True, True), ("one", True, False), ("two", False, False)],
)
def test_an_unnumbered_record_counts_beside_a_numbered_one_while_a_name_is_shared(
    unnumbered: str, twin: bool, uncertain: bool
) -> None:
    matcher = ToolCallMatcher([
        _on(1, "one", ident="a", at=0.0), _on(None, unnumbered, ident="b", at=2.0),
    ])
    match = matcher.match(None, "status", {}, server="s", session=2, twin=twin)
    assert _text(match) == "one"
    assert match.answer_uncertain is uncertain


@pytest.mark.parametrize("together", [True, False])
def test_the_dispatcher_sees_two_open_connections_of_one_name(
    tmp_path: Path, together: bool
) -> None:
    """Open at once, an unnumbered record may be either's. One after the other, as a new
    connection for each call, the recorded order says whose it is."""
    pytest.importorskip("mcp")
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session as connect

    async def run() -> None:
        if together:
            async with connect(FastMCP("s")) as one, connect(FastMCP("s")) as two:
                await two.call_tool("status", {})
                await one.call_tool("status", {})
            return
        for _ in range(2):
            async with connect(FastMCP("s")) as only:
                await only.call_tool("status", {})

    records = [
        _record("s", "one", ident="1", start=0, end=1),
        _record("s", "two", ident="2", start=2, end=3),
    ]
    log = tmp_path / "events.jsonl"
    dispatcher = MockToolDispatcher(records, events=ReplayEventLog(log))
    dispatcher.install()
    try:
        asyncio.run(run())
    finally:
        dispatcher.uninstall()
    report = summarize(
        [], records, read_events(log), divergence_policy="fail", substitute_tools=True
    ).as_dict()
    assert report.get("tool_calls_answer_uncertain", 0) == (2 if together else 0)


_SEQUENTIAL_AGENT = r'''
import asyncio, os
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session as connect


def server(says):
    s = FastMCP("twin")

    @s.tool()
    async def status() -> str:
        return says

    return s


async def main():
    async with connect(server("status of one")) as one, connect(server("status of two")) as two:
        order = [two, one] if os.path.exists("swap") else [one, two]
        answers = [(await s.call_tool("status", {})).content[0].text for s in order]
        print("".join(sorted(answers)))


asyncio.run(main())
'''


@pytest.mark.parametrize("swapped", [False, True])
def test_captured_sequential_calls_to_two_servers_of_one_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swapped: bool
) -> None:
    """The recorded order replays as faithful; another order is said, not failed."""
    pytest.importorskip("mcp")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(_SEQUENTIAL_AGENT)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    captured = _runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)]
    )
    assert captured.exit_code == 0, captured.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    records = [
        json.loads(line)
        for line in (capsule / "tool-calls.jsonl").read_text().splitlines()
    ]
    assert [r["extensions"][MCP_SESSION_EXT] for r in records] == [1, 2]
    if swapped:
        (tmp_path / "swap").touch()

    result = _runner.invoke(
        app, ["replay", str(capsule), "-o", str(replays), "--require-faithful"]
    )

    (made,) = list(replays.iterdir())
    report = yaml.safe_load((made / "replay_result.yaml").read_text())
    assert report["status"] == "success", report
    if swapped:
        assert result.exit_code == 4, (result.output, report)
        assert report["replay_contract"]["tool_calls_answer_uncertain"] == 2
        assert report["fidelity"]["verdict"] == "not_compared", report["fidelity"]
    else:
        assert result.exit_code == 0, (result.output, report)
        assert report["fidelity"]["verdict"] == "faithful", report["fidelity"]


def _versioned(session: int, version: str, text: str, *, ident: str, at: float) -> Any:
    record = _on(session, text, ident=ident, at=at)
    record["mcp"]["server_version"] = version
    return record


@pytest.mark.parametrize(
    ("recorded", "live", "uncertain"),
    [
        # The first connection now goes to the server the second one went to.
        (("1", "2"), ("2", "1"), True),
        (("1", "2"), ("1", "2"), False),
        # Nothing tells the two apart, so a swap looks like the recorded run.
        (("1", "1"), ("1", "1"), False),
        # Both servers upgraded since capture: no record holds the live version.
        (("1", "2"), ("3", "3"), False),
        # No version to compare, on either side.
        (("unknown", "2"), ("2", "unknown"), False),
    ],
)
def test_a_connection_that_reports_another_connections_version_is_uncertain(
    recorded: tuple[str, str], live: tuple[str, str], uncertain: bool
) -> None:
    matcher = ToolCallMatcher([
        _versioned(1, recorded[0], "of one", ident="1", at=0),
        _versioned(2, recorded[1], "of other", ident="2", at=2),
    ])
    for session, version in enumerate(live, start=1):
        match = matcher.match(None, "status", {}, server="s", session=session, version=version)
        assert match.answer_uncertain is uncertain


def test_another_version_with_the_same_answer_is_not_uncertain() -> None:
    matcher = ToolCallMatcher([
        _versioned(1, "1", "same", ident="1", at=0),
        _versioned(2, "2", "same", ident="2", at=2),
    ])
    match = matcher.match(None, "status", {}, server="s", session=1, version="2")
    assert not match.answer_uncertain


_ONE_AFTER_THE_OTHER_AGENT = r'''
import asyncio, os, sys
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session as connect


def server(which):
    s = FastMCP("twin")
    s._mcp_server.version = which if sys.argv[1] == "versions" else "1"

    @s.tool()
    async def status() -> str:
        return f"status of {which}"

    return s


async def main():
    answers = []
    for which in ["two", "one"] if os.path.exists("swap") else ["one", "two"]:
        async with connect(server(which)) as session:
            answers.append((await session.call_tool("status", {})).content[0].text)
    print("".join(sorted(answers)))


asyncio.run(main())
'''


@pytest.mark.parametrize(
    ("servers", "swapped", "exit_code"),
    [
        ("versions", False, 0),
        ("versions", True, 4),
        # A stated limit: the replay sees the same names, numbers and calls as at capture.
        ("alike", True, 0),
    ],
)
def test_servers_of_one_name_opened_one_after_the_other_in_another_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, servers: str, swapped: bool, exit_code: int
) -> None:
    pytest.importorskip("mcp")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(_ONE_AFTER_THE_OTHER_AGENT)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    captured = _runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(agent), servers]
    )
    assert captured.exit_code == 0, captured.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    if swapped:
        (tmp_path / "swap").touch()

    result = _runner.invoke(
        app, ["replay", str(capsule), "-o", str(replays), "--require-faithful"]
    )

    (made,) = list(replays.iterdir())
    report = yaml.safe_load((made / "replay_result.yaml").read_text())
    assert result.exit_code == exit_code, (result.output, report)
    uncertain = report["replay_contract"].get("tool_calls_answer_uncertain", 0)
    assert uncertain == (2 if exit_code else 0), report
