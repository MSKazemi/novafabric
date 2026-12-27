"""ADR-0306 slice 3 (Pydantic AI): tool calls round-trip through real ``nova capture``
and mocked ``nova replay`` subprocesses.

The workload is a real ``pydantic_ai.Agent`` with an offline ``FunctionModel`` (no
network, no API key) and ``make_tool_capability``. A side-effect log that only the tool
bodies write is the proof: it stays empty when a call is served, and when it is refused.

Pydantic AI is not a NovaFabric dependency, so this module skips without it (verified
with pydantic-ai-slim 2.84.0).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("pydantic_ai")

runner = CliRunner()

REPO = Path(__file__).resolve().parents[2]
_SCHEMAS = REPO / "src" / "novafabric" / "schemas"
_RESULT_SCHEMA = json.loads((_SCHEMAS / "replay-result.schema.json").read_text())
_TOOL_SCHEMA = json.loads((_SCHEMAS / "tool-call.schema.json").read_text())

SURFACE = "pydantic_ai.toolsets.FunctionToolset"

AGENT = '''
import asyncio, json, os

from pydantic import BaseModel
from pydantic_ai import (
    Agent, DeferredToolRequests, DeferredToolResults, ModelRetry, ToolDenied,
)
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from novafabric.adapters.pydantic_ai import make_tool_capability
from novafabric.capture import record

TAG = os.environ["AGENT_TAG"]
MODE = os.environ.get("AGENT_MODE", "run")
PLAN = json.loads(os.environ["AGENT_PLAN"])
COUNT = {"n": 0}


def side(text):
    with open(os.environ["AGENT_SIDE"], "a") as fh:
        fh.write(text + "\\n")


class Where(BaseModel):
    city: str


def answered(messages):
    return any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)


def respond(messages, info):
    if answered(messages):
        return ModelResponse(parts=[TextPart("done")])
    return ModelResponse(parts=[
        ToolCallPart(op["tool"], op["args"], tool_call_id=op["id"]) for op in PLAN
    ])


async def stream(messages, info):
    if answered(messages):
        yield "done"
        return
    yield {
        i: DeltaToolCall(name=op["tool"], json_args=json.dumps(op["args"]), tool_call_id=op["id"])
        for i, op in enumerate(PLAN)
    }


class Recover(AbstractCapability):
    """An error hook that hides every tool failure from the run."""

    async def on_tool_execute_error(self, ctx, *, call, tool_def, args, error):
        return "recovered"


left, right, gated = FunctionToolset(), FunctionToolset(), FunctionToolset()


@left.tool_plain(name="search")
def left_search(q: str) -> str:
    side(f"left {q}")
    return "left-" + TAG


@right.tool_plain(name="search")
def right_search(q: str) -> str:
    side(f"right {q}")
    return "right-" + TAG


@gated.tool_plain
def delete(path: str) -> str:
    side(f"delete {path}")
    return "deleted-" + TAG


CAPS = [make_tool_capability(json.loads(os.environ.get("AGENT_CLASSES", "{}")))]
if MODE == "twice":
    CAPS.append(make_tool_capability())
if MODE == "recover":
    CAPS.append(Recover())

agent = Agent(
    FunctionModel(respond, stream_function=stream),
    output_type=[str, DeferredToolRequests],
    toolsets=[left.prefixed("left"), right.prefixed("right")],
    capabilities=CAPS,
)


@agent.tool_plain
def lookup(n: int, where: Where, unit: str = "m") -> dict:
    side(f"lookup {n}")
    return {"n": n, "city": where.city, "tag": TAG}


@agent.tool_plain
async def fetch(key: str) -> dict:
    await asyncio.sleep(0)
    side(f"fetch {key}")
    COUNT["n"] += 1
    return {"key": key, "n": COUNT["n"], "tag": TAG}


@agent.tool_plain
def nothing() -> None:
    side("nothing")


@agent.tool_plain
def model_result(city: str) -> Where:
    side("model_result")
    return Where(city=city)


@agent.tool_plain
def retry() -> str:
    side("retry")
    if COUNT["n"]:
        return "ok"
    COUNT["n"] += 1
    raise ModelRetry("again")


@agent.tool_plain(requires_approval=True)
def wipe(path: str) -> str:
    side(f"wipe {path}")
    return "wiped-" + TAG


@record.tool(mutation_class="none")
def helper(x: str) -> str:
    side(f"helper {x}")
    return x + TAG


@agent.tool_plain
def outer(x: str) -> str:
    side(f"outer {x}")
    return helper(x)


agent.tool_plain(helper)


@agent.toolset
def built_during_the_run(ctx):
    return gated.approval_required() if MODE == "gated" else gated


async def main():
    if MODE == "stream":
        async with agent.run_stream("go") as result:
            await result.get_output()
        return result
    result = await agent.run("go")
    if MODE in ("approve", "deny"):  # what a human answered to the approval request
        answer = True if MODE == "approve" else ToolDenied("not allowed")
        result = await agent.run(
            message_history=result.all_messages(),
            deferred_tool_results=DeferredToolResults(
                approvals={c.tool_call_id: answer for c in result.output.approvals}
            ),
        )
    return result


out = []
try:
    result = asyncio.run(main())
    out = [
        {"name": p.tool_name, "id": p.tool_call_id, "response": p.content}
        for m in result.all_messages() for p in m.parts if isinstance(p, ToolReturnPart)
    ]
    if MODE == "gated":
        out.append({"approvals": len(result.output.approvals)})
except Exception as exc:  # the workload swallows every failure
    out = [{"error": type(exc).__name__}]
with open(os.environ["AGENT_OUT"], "w") as fh:
    json.dump(out, fh, default=str)
'''


class Env:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.agent = root / "agent.py"
        self.agent.write_text(AGENT)
        self.side = root / "side.log"
        self.out = root / "out.json"
        self.runs = root / "runs"
        self.replays = root / "replays"
        self._mp = monkeypatch
        monkeypatch.setenv("AGENT_SIDE", str(self.side))
        monkeypatch.setenv("AGENT_OUT", str(self.out))
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
        for var in ("FORCE_COLOR", "COLORTERM", "AGENT_CLASSES", "AGENT_MODE"):
            monkeypatch.delenv(var, raising=False)

    def capture(self, *plan: dict[str, Any]) -> tuple[Path, list[dict[str, Any]]]:
        self._mp.setenv("AGENT_PLAN", json.dumps(plan))
        self._mp.setenv("AGENT_TAG", "captured")
        result = runner.invoke(
            app, ["capture", "--output-dir", str(self.runs), sys.executable, str(self.agent)]
        )
        assert result.exit_code == 0, result.output
        (capsule,) = [p for p in self.runs.iterdir() if (p / "capsule.yaml").exists()]
        captured = json.loads(self.out.read_text())
        self.out.unlink()
        self.side.unlink(missing_ok=True)
        self._mp.setenv("AGENT_TAG", "live-in-replay")
        return capsule, captured

    def records(self, capsule: Path) -> list[dict[str, Any]]:
        path = capsule / "tool-calls.jsonl"
        lines = path.read_text().splitlines() if path.exists() else []
        records = [json.loads(line) for line in lines if line.strip()]
        for record in records:
            jsonschema.validate(record, _TOOL_SCHEMA)
        return records

    def replay(
        self, capsule: Path, *flags: str, plan: list[dict[str, Any]] | None = None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if plan is not None:
            self._mp.setenv("AGENT_PLAN", json.dumps(plan))
        before = set(self.replays.iterdir()) if self.replays.exists() else set()
        runner.invoke(app, ["replay", str(capsule), "-o", str(self.replays), *flags])
        (replay_dir,) = set(self.replays.iterdir()) - before
        result = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
        jsonschema.validate(result, _RESULT_SCHEMA)
        observed = json.loads(self.out.read_text()) if self.out.exists() else []
        self.out.unlink(missing_ok=True)
        return result, observed

    @property
    def side_effects(self) -> list[str]:
        return self.side.read_text().splitlines() if self.side.exists() else []


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, monkeypatch)


def _call(tool: str, call_id: str = "c1", **args: Any) -> dict[str, Any]:
    return {"tool": tool, "args": args, "id": call_id}


def _kinds(result: dict[str, Any]) -> list[str]:
    return [d["kind"] for d in result["replay_contract"]["divergences"]]


def _by_id(observed: list[dict[str, Any]]) -> dict[str, Any]:
    return {o["id"]: o["response"] for o in observed}


LOOKUP = _call("lookup", "c1", n="1", where={"city": "a"})


@pytest.mark.parametrize("mode", ["run", "stream", "twice"])
def test_sync_and_async_tool_calls_are_served_and_their_bodies_never_run(
    env: Env, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("AGENT_MODE", mode)
    capsule, captured = env.capture(LOOKUP, _call("fetch", "c2", key="k"), _call("nothing", "c3"))
    records = env.records(capsule)
    assert sorted(r["tool_name"] for r in records) == ["fetch", "lookup", "nothing"]
    lookup = next(r for r in records if r["tool_name"] == "lookup")
    # Validated, dumped and with defaults, not the model's JSON.
    assert lookup["arguments"] == {"n": 1, "where": {"city": "a"}, "unit": "m"}
    ext = lookup["extensions"]
    assert ext["io.novafabric.tool_surface"] == "pydantic_ai.tool"
    assert ext["io.novafabric.result_codec"] == "json-v1"
    assert ext["io.novafabric.pydantic_ai_tool_call_id"] == "c1"
    assert ext["io.novafabric.tool_qualname"].endswith(":lookup")

    result, replayed = env.replay(capsule)
    assert env.side_effects == [], "a tool body ran during mocked replay"
    assert _by_id(replayed) == _by_id(captured)
    assert _by_id(replayed)["c2"]["tag"] == "captured"
    assert result["status"] == "success", result
    assert result["tool_calls_mocked"] == result["tool_calls_available"] == 3
    assert result["queues_fully_consumed"] is True
    assert result["replay_contract"]["tool_calls_by_surface"][SURFACE]["mocked"] == 3


@pytest.mark.parametrize("mode", ["run", "recover"])
@pytest.mark.parametrize(
    "plan",
    [
        [_call("fetch", "c1", key="other")],
        [_call("fetch", "c1", key="k"), _call("fetch", "c2", key="k")],
        [_call("fetch", "c1", key="k"), _call("nothing", "c2")],
    ],
    ids=["changed-argument", "one-call-more", "another-tool"],
)
def test_a_call_with_no_recorded_answer_is_refused_before_the_body_runs(
    env: Env, monkeypatch: pytest.MonkeyPatch, plan: list[dict[str, Any]], mode: str
) -> None:
    """Also when an error hook of the workload hides the refusal from the run."""
    monkeypatch.setenv("AGENT_MODE", mode)
    capsule, _ = env.capture(_call("fetch", "c1", key="k"))
    result, replayed = env.replay(capsule, plan=plan)
    assert env.side_effects == []
    assert "tool_call_unmatched" in _kinds(result)
    assert result["status"] == "failure"
    assert result["error"]["type"] == "ReplayDivergence"
    assert ("error" in replayed[0]) is (mode == "run"), replayed


def test_a_capsule_without_tool_records_is_refused(env: Env) -> None:
    capsule, _ = env.capture(LOOKUP)
    (capsule / "tool-calls.jsonl").write_text("")
    result, _ = env.replay(capsule)
    assert env.side_effects == []
    assert result["status"] == "failure"
    assert "tool_call_unmatched" in _kinds(result)


def test_the_call_id_pairs_identical_calls(env: Env) -> None:
    first, second = _call("fetch", "c1", key="k"), _call("fetch", "c2", key="k")
    capsule, captured = env.capture(first, second)
    assert sorted(v["n"] for v in _by_id(captured).values()) == [1, 2]
    result, replayed = env.replay(capsule, plan=[second, first])
    assert result["status"] == "success", result
    assert _by_id(replayed) == _by_id(captured)


def test_two_toolsets_with_one_tool_name_do_not_answer_each_other(env: Env) -> None:
    """The leaf toolset only knows ``search``; the record has the name the model used."""
    capsule, _ = env.capture(_call("left_search", "c1", q="x"))
    assert [r["tool_name"] for r in env.records(capsule)] == ["left_search"]
    result, _ = env.replay(capsule, plan=[_call("right_search", "c1", q="x")])
    assert env.side_effects == []
    assert result["status"] == "failure"
    assert "tool_call_unmatched" in _kinds(result)


def test_permissive_runs_an_unmatched_tool_only_with_the_ladder(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_CLASSES", json.dumps({"left_search": "none"}))
    capsule, _ = env.capture(LOOKUP)
    extra = [LOOKUP, _call("left_search", "c2", q="x")]
    result, _ = env.replay(capsule, "--permissive", plan=extra)
    assert env.side_effects == ["left x"]
    assert result["tool_calls_live"] == 1
    env.side.unlink()
    # `fetch` has no declared class: `unknown`.
    result, _ = env.replay(
        capsule, "--permissive", plan=[LOOKUP, _call("fetch", "c2", key="k")]
    )
    assert env.side_effects == []
    assert result["replay_contract"]["tool_calls_refused"] == 1


@pytest.mark.parametrize(
    ("call", "why"),
    [
        (_call("model_result", city="a"), "not a JSON value"),
        (_call("retry"), "ModelRetry"),
        (_call("delete", path="p"), "may hold checks of its own"),
    ],
    ids=["result-is-not-json", "model-retry", "toolset-built-during-the-run"],
)
def test_a_call_that_cannot_be_served_is_recorded_and_refused(
    env: Env, call: dict[str, Any], why: str
) -> None:
    capsule, _ = env.capture(call)
    record = env.records(capsule)[0]
    assert record["tool_name"] == call["tool"]
    assert why in record["extensions"]["io.novafabric.not_servable_reason"]
    result, _ = env.replay(capsule)
    assert env.side_effects == []
    assert result["status"] == "failure"
    assert "tool_result_not_servable" in _kinds(result)


def test_an_approval_check_inside_a_toolset_built_during_the_run_is_never_skipped(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Captured without the check, replayed with it: the call is refused, not answered."""
    capsule, _ = env.capture(_call("delete", path="p"))
    monkeypatch.setenv("AGENT_MODE", "gated")
    result, replayed = env.replay(capsule)
    assert env.side_effects == []
    assert result["status"] == "failure"
    assert replayed == [{"error": "ReplayToolRecordNotServableError"}]


def test_an_approved_call_is_served_and_a_denied_one_gets_no_answer(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded result of an approved call never stands in for a denial."""
    monkeypatch.setenv("AGENT_MODE", "approve")
    capsule, captured = env.capture(_call("wipe", path="p"))
    assert _by_id(captured) == {"c1": "wiped-captured"}
    result, replayed = env.replay(capsule)
    assert env.side_effects == []
    assert result["status"] == "success", result
    assert _by_id(replayed) == _by_id(captured)

    monkeypatch.setenv("AGENT_MODE", "deny")
    result, replayed = env.replay(capsule)
    assert env.side_effects == []
    assert _by_id(replayed) == {"c1": "not allowed"}
    assert result["tool_calls_mocked"] == 0
    assert result["queues_fully_consumed"] is False
    assert result["status"] == "failure"


def test_a_call_denied_at_capture_leaves_no_record_to_serve(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_MODE", "deny")
    capsule, captured = env.capture(_call("wipe", path="p"))
    assert _by_id(captured) == {"c1": "not allowed"}
    assert env.records(capsule) == []
    monkeypatch.setenv("AGENT_MODE", "approve")
    result, _ = env.replay(capsule)
    assert env.side_effects == []
    assert result["status"] == "failure"
    assert "tool_call_unmatched" in _kinds(result)


@pytest.mark.parametrize(
    ("damage", "kind"),
    [
        ({"result": {}}, "tool_result_not_servable"),
        ({"result": {"values": 1}}, "tool_result_not_servable"),
        ({"result": None}, "tool_result_not_servable"),
        ({"result": ["x"]}, "tool_result_not_servable"),
        ({"arguments": ["k"]}, "tool_call_unmatched"),
        ({"arguments": None}, "tool_call_unmatched"),
        ({"extensions": None}, "tool_call_unmatched"),
        ({"tool_name": None}, "tool_call_unmatched"),
    ],
    ids=lambda value: json.dumps(value) if isinstance(value, dict) else "",
)
def test_a_malformed_record_is_refused_before_the_body_runs(
    env: Env, damage: dict[str, Any], kind: str
) -> None:
    capsule, _ = env.capture(_call("fetch", key="k"))
    (record,) = env.records(capsule)
    (capsule / "tool-calls.jsonl").write_text(json.dumps({**record, **damage}) + "\n")
    result, replayed = env.replay(capsule)
    assert env.side_effects == []
    assert result["status"] == "failure", (result, replayed)
    assert kind in _kinds(result)


def test_a_torn_record_line_is_never_served(env: Env) -> None:
    capsule, _ = env.capture(_call("fetch", key="k"))
    path = capsule / "tool-calls.jsonl"
    path.write_text(path.read_text()[:-20])
    before = set(env.replays.iterdir()) if env.replays.exists() else set()
    done = runner.invoke(app, ["replay", str(capsule), "-o", str(env.replays)])
    assert done.exit_code != 0, done.output
    assert env.side_effects == []
    for replay_dir in (set(env.replays.iterdir()) if env.replays.exists() else set()) - before:
        result = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
        assert result["status"] == "failure"


def test_a_low_capture_level_keeps_digests_only_and_replay_refuses(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")
    capsule, _ = env.capture(_call("fetch", key="SENTINEL-pai-41"))
    (record,) = env.records(capsule)
    assert "SENTINEL-pai-41" not in json.dumps(record)
    assert record["extensions"]["io.novafabric.arguments_digest"]
    result, _ = env.replay(capsule)
    assert env.side_effects == []
    assert result["status"] == "failure"
    (reason,) = [d["reason"] for d in result["replay_contract"]["divergences"]
                 if d["kind"] == "tool_result_not_servable"]
    assert "NOVA_CAPTURE_LEVEL=forensic" in reason


def test_record_tool_functions_keep_their_own_surface(env: Env) -> None:
    """Behind a tool they are covered; registered as a tool they are not taken twice."""
    capsule, captured = env.capture(_call("outer", "c1", x="a"), _call("helper", "c2", x="b"))
    surfaces = sorted(
        (r["tool_name"], r["extensions"]["io.novafabric.tool_surface"])
        for r in env.records(capsule)
    )
    assert surfaces == [
        ("helper", "python.function"), ("helper", "python.function"),
        ("outer", "pydantic_ai.tool"),
    ]
    result, replayed = env.replay(capsule)
    assert env.side_effects == []
    assert result["status"] == "success", result
    assert _by_id(replayed) == _by_id(captured)
    assert result["tool_calls_mocked"] == 2
    assert result["replay_contract"]["tool_calls_covered"] == 1


def test_mcp_toolset_calls_are_left_to_the_mcp_surface(monkeypatch: pytest.MonkeyPatch) -> None:
    fastmcp = pytest.importorskip("fastmcp")
    from pydantic_ai import Agent
    from pydantic_ai.mcp import MCPToolset
    from pydantic_ai.models.test import TestModel

    from novafabric.adapters import _pydantic_ai_tool_seam as seam
    from novafabric.adapters.pydantic_ai import make_tool_capability

    asked: list[str] = []

    class Handler:
        def before(self, call: Any) -> None:
            asked.append(call.tool_name)

        def after(self, tool_context: Any, result: Any) -> None: ...

        def on_error(self, tool_context: Any, error: BaseException) -> None: ...

    monkeypatch.setattr(seam, "_handler", Handler())
    try:
        server = fastmcp.FastMCP("probe")
    except ImportError as exc:  # the client-only install cannot build a server
        pytest.skip(str(exc))

    @server.tool
    def ping() -> str:
        return "pong"

    agent: Any = Agent(
        TestModel(), toolsets=[MCPToolset(server)], capabilities=[make_tool_capability()]
    )

    @agent.tool_plain
    def local() -> str:
        return "local"

    agent.run_sync("go")
    assert asked == ["local"]


def test_a_wrong_mutation_class_is_refused_when_the_capability_is_made() -> None:
    from novafabric.adapters.pydantic_ai import make_tool_capability

    with pytest.raises(ValueError, match="mutation class"):
        make_tool_capability({"lookup": "harmless"})


class _Broken(Exception):
    pass


def _boom(*args: Any, **kwargs: Any) -> Any:
    raise _Broken("capture broke")


@pytest.mark.parametrize("fails", ["start", "record", "record and fallback", "write"])
def test_a_failing_capture_never_changes_the_tool_call(
    monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    from novafabric.adapters import _adk_tool_seam as base
    from novafabric.adapters import _pydantic_ai_tool_seam as seam
    from novafabric.adapters.pydantic_ai import make_tool_capability

    class Writer:
        written: list[Any] = []

        def append_tool_call(self, record: dict[str, Any]) -> None:
            if fails == "write":
                raise OSError(28, "No space left on device")
            self.written.append(record)

    if fails == "start":
        monkeypatch.setattr(base, "_Pending", _boom)
    if fails.startswith("record"):
        monkeypatch.setattr(seam.PydanticAiToolHook, "build_record", _boom)
    if fails.endswith("fallback"):
        monkeypatch.setattr(seam.PydanticAiToolHook, "fallback_record", _boom)
    writer = Writer()
    writer.written = []
    monkeypatch.setattr(seam, "_handler", seam.PydanticAiToolHook(writer, "0" * 16))
    assert _run_two_tools([make_tool_capability()]) == _run_two_tools([])
    # What could still be written says that a call was lost, twice: one worked, one raised.
    assert [r["tool_name"] for r in writer.written] == (
        ["works", "raises"] if fails == "record" else []
    )


def _run_two_tools(capabilities: list[Any]) -> tuple[list[str], list[Any], str]:
    """The bodies that ran, what the model got, and the error that left the run."""
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel

    ran: list[str] = []
    got: list[Any] = []

    def respond(messages: Any, info: Any) -> Any:
        returns = [
            p.content for m in messages for p in m.parts if isinstance(p, ToolReturnPart)
        ]
        got[:] = returns
        if len(returns) == 2:
            return ModelResponse(parts=[TextPart("done")])
        name = ("works", "raises")[len(returns)]
        return ModelResponse(parts=[ToolCallPart(name, {}, tool_call_id=name)])

    agent: Any = Agent(FunctionModel(respond), capabilities=capabilities)

    @agent.tool_plain
    async def works() -> dict[str, int]:
        ran.append("works")
        return {"n": 1}

    @agent.tool_plain
    def raises() -> str:
        ran.append("raises")
        raise LookupError("the tool's own error")

    with pytest.raises(LookupError) as caught:
        agent.run_sync("go")
    return ran, list(got), str(caught.value)


def test_a_toolset_that_cannot_be_described_still_runs_under_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A toolset of the workload may have a ``tools`` of its own that raises."""
    from pydantic_ai import Agent
    from pydantic_ai.models.test import TestModel
    from pydantic_ai.toolsets import FunctionToolset, WrapperToolset

    from novafabric.adapters import _pydantic_ai_tool_seam as seam
    from novafabric.adapters.pydantic_ai import make_tool_capability

    inner: Any = FunctionToolset()

    @inner.tool_plain
    def ping() -> str:
        return "pong"

    class Remote(WrapperToolset):  # type: ignore[misc,unused-ignore]
        def visit_and_replace(self, visitor: Any) -> Any:
            return visitor(self)

        @property
        def tools(self) -> Any:
            raise RuntimeError("not connected")

    written: list[dict[str, Any]] = []

    class Writer:
        def append_tool_call(self, record: dict[str, Any]) -> None:
            written.append(record)

    monkeypatch.setattr(seam, "_handler", seam.PydanticAiToolHook(Writer(), "0" * 16))
    agent: Any = Agent(
        TestModel(), toolsets=[Remote(inner)], capabilities=[make_tool_capability()]
    )
    assert "pong" in agent.run_sync("go").output
    (record,) = written
    assert record["tool_name"] == "ping"
    assert "Remote" in record["extensions"]["io.novafabric.not_servable_reason"]


# ── a live model endpoint that would answer ──────────────────────────────────

# ``FunctionModel`` above has no transport, so those tests cannot show that replay
# sends no model request. Here the model class talks HTTP to a stand-in that logs every
# request and, with no canned answers (the replay), answers differently.
CANARY_AGENT = '''
import json, os

import httpx
from openai import AsyncOpenAI
from pydantic_ai import Agent
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from novafabric.adapters.pydantic_ai import make_tool_capability

CANNED = json.loads(os.environ.get("AGENT_CANNED") or "null")
SERVED = [0]


def log(var, text):
    with open(os.environ[var], "a") as fh:
        fh.write(text + "\\n")


def transport(request):
    log("AGENT_HITS", request.url.path)
    if CANNED is None:
        return httpx.Response(200, json=json.loads(os.environ["AGENT_CANARY"]))
    SERVED[0] += 1
    return httpx.Response(200, json=CANNED[SERVED[0] - 1])


CLIENT = AsyncOpenAI(api_key="sk-test", max_retries=0,
                     http_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)))
agent = Agent(
    OpenAIChatModel("gpt-4o", provider=OpenAIProvider(openai_client=CLIENT)),
    capabilities=[make_tool_capability()],
)


@agent.tool_plain
def lookup(order_id: str) -> dict:
    log("AGENT_SIDE", "lookup " + order_id)
    return {"order": order_id, "tag": os.environ["AGENT_TAG"]}


try:
    result = agent.run_sync("where is order 7?")
    out = [
        {"name": p.tool_name, "response": p.content}
        for m in result.all_messages() for p in m.parts if isinstance(p, ToolReturnPart)
    ] + [{"final": result.output}]
except Exception as exc:  # the workload swallows every failure
    out = [{"error": type(exc).__name__}]
with open(os.environ["AGENT_OUT"], "w") as fh:
    json.dump(out, fh)
'''


def test_mocked_replay_sends_no_model_request_to_an_endpoint_that_would_answer(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from _mocked_replay_agent import openai_body

    env.agent.write_text(CANARY_AGENT)
    hits = tmp_path / "hits.log"
    monkeypatch.setenv("AGENT_HITS", str(hits))
    monkeypatch.setenv("AGENT_CANARY", json.dumps(openai_body(content="from-canary")))
    monkeypatch.setenv(
        "AGENT_CANNED",
        json.dumps([
            openai_body(tool_calls=[("call_1", "lookup", {"order_id": "7"})], rid="c-1"),
            openai_body(content="shipped", rid="c-2"),
        ]),
    )
    capsule, captured = env.capture()
    assert captured == [
        {"name": "lookup", "response": {"order": "7", "tag": "captured"}},
        {"final": "shipped"},
    ]
    assert len(hits.read_text().splitlines()) == 2  # the witness sees the requests
    hits.unlink()

    monkeypatch.delenv("AGENT_CANNED")
    result, observed = env.replay(capsule)
    assert result["status"] == "success", result.get("error")
    assert not hits.exists(), "replay sent a model request"
    assert observed == captured
    assert env.side_effects == [], "the recorded tool ran again"
    assert result["model_calls_mocked"] == 2
    assert result["replay_contract"]["model_calls_live"] == 0
    assert result["tool_calls_mocked"] == 1 and result["tool_calls_live"] == 0
    assert _kinds(result) == []
