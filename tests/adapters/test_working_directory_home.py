"""Adapter capsules abbreviate HOME only where it is a whole leading path."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

Work = Callable[[], None]


def _nothing() -> None:
    pass


def _shared(runs: Path, work: Work = _nothing) -> None:
    from novafabric.adapters._capsule import begin_capture

    capture = begin_capture(framework="crewai", run_name="r", data_dir=runs)
    work()
    capture.finish()


def _langgraph(runs: Path, work: Work = _nothing) -> None:
    from novafabric.adapters.langgraph import _WrappedGraph

    graph = SimpleNamespace(invoke=lambda value, config=None: work() or value)
    _WrappedGraph(graph, run_name="r", data_dir=runs, tags={}).invoke({})


def _openai_agents(runs: Path, work: Work = _nothing) -> None:
    from novafabric.adapters.openai_agents import NovaCapsuleTracingProcessor

    processor = NovaCapsuleTracingProcessor(runs)
    trace = SimpleNamespace(trace_id="t", name="r")
    processor.on_trace_start(trace)
    work()
    processor.on_trace_end(trace)


def _google_adk(runs: Path, work: Work = _nothing) -> None:
    from novafabric.adapters.google_adk import NovaAdkPlugin

    async def run() -> None:
        plugin = NovaAdkPlugin(runs)
        context = SimpleNamespace(invocation_id="i")
        await plugin.before_run_callback(invocation_context=context)
        work()
        await plugin.after_run_callback(invocation_context=context)

    asyncio.run(run())


def _a2a(runs: Path, work: Work = _nothing) -> None:
    from novafabric.adapters.a2a import NovaA2AInterceptor

    async def run() -> None:
        interceptor = NovaA2AInterceptor(runs)
        args = SimpleNamespace(
            method="send_message",
            agent_card=SimpleNamespace(name="a"),
            input={},
            result={},
        )
        await interceptor.before(args)
        work()
        await interceptor.after(args)

    asyncio.run(run())


ADAPTERS = [_shared, _langgraph, _openai_agents, _google_adk, _a2a]


@pytest.mark.parametrize("drive", ADAPTERS)
@pytest.mark.parametrize(
    ("home", "cwd", "recorded"),
    [
        ("bob", "bob/project", "~/project"),
        ("bob", "bobby/project", None),  # a sibling that shares the prefix
        ("/", "work", None),  # a container user whose HOME is the root
        ("/work", "work", None),  # HOME's text further down the path
    ],
)
def test_adapter_abbreviates_home_only_as_whole_path_components(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    drive: Callable[..., None],
    home: str,
    cwd: str,
    recorded: str | None,
) -> None:
    work = tmp_path / cwd
    work.mkdir(parents=True)
    monkeypatch.chdir(work)
    # An absolute *home* replaces tmp_path in the join.
    monkeypatch.setenv("HOME", str(tmp_path / home))

    drive(tmp_path / "runs")

    (manifest,) = (tmp_path / "runs").glob("*/capsule.yaml")
    written = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    assert written["working_directory"] == (recorded or str(work))


def test_environment_lock_abbreviates_home_only_as_whole_path_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture.env import capture_environment

    monkeypatch.setenv("HOME", str(tmp_path / "bob"))
    interpreter = str(tmp_path / "bobby" / "python")
    monkeypatch.setattr(sys, "executable", interpreter)

    lock = capture_environment(created_at="2026-01-01T00:00:00Z", run_id="r")

    assert lock["python"]["executable_path"] == interpreter


@pytest.mark.skipif(sys.platform == "win32", reason="cannot remove the cwd")
@pytest.mark.parametrize("drive", ADAPTERS)
def test_workload_that_removes_its_working_directory_still_gets_a_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drive: Callable[..., None]
) -> None:
    gone = tmp_path / "build"
    gone.mkdir()
    monkeypatch.chdir(gone)

    drive(tmp_path / "runs", gone.rmdir)

    (manifest,) = (tmp_path / "runs").glob("*/capsule.yaml")
    written = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    assert written["working_directory"].endswith("/build")
    assert (manifest.parent / "env.lock").is_file()
    assert (manifest.parent / "redaction-proof.json").is_file()
