"""The scope rules through an agent loop: ``smolagents``, stand-in and real (ADR-0224).

The ``real`` variants skip unless ``smolagents`` is importable. The model is scripted and
nothing touches the network; the tool makes the model call that must land in its own
run's capsule and nowhere else.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from adapters.test_smolagents import FakeBackend, RealBackend

from capture.test_hook_lifecycle import (
    _TIMEOUT,
    _capsules,
    _layers,
    _llm,
    _native_thread,
    _tags,
    _unattributed,
    _wire,
)
from novafabric.adapters.smolagents import wrap_agent
from novafabric.capture import hooks


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    monkeypatch.delenv(hooks.STRICT_ENV_VAR, raising=False)
    hooks.uninstall_all()
    yield
    hooks.uninstall_all()


@pytest.fixture(params=["fake", "real"])
def backend(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Any:
    if request.param == "fake":
        return FakeBackend(monkeypatch)
    return RealBackend()


def _agent(backend: Any, root: Path, tool: Callable[[], str]) -> Any:
    def lookup(sku: str = "") -> str:
        return tool()

    agent = backend.agent(
        [("call", "lookup", {"sku": "x"}), ("final", "done")], tools={"lookup": lookup}
    )
    return wrap_agent(agent, data_dir=root)


def _sole(root: Path) -> Path:
    found = _capsules(root)
    assert len(found) == 1
    return found[0]


def _digest(capsule_dir: Path) -> str:
    sha = hashlib.sha256()
    for path in sorted(p for p in capsule_dir.rglob("*") if p.is_file()):
        sha.update(str(path.relative_to(capsule_dir)).encode() + b"\0")
        sha.update(path.read_bytes() + b"\0")
    return sha.hexdigest()


def test_concurrent_runs_keep_their_own_calls(backend: Any, tmp_path: Path) -> None:
    both_inside = threading.Barrier(2)

    def tool_for(tag: str) -> Callable[[], str]:
        def tool() -> str:
            both_inside.wait(_TIMEOUT)
            _llm(tag)
            both_inside.wait(_TIMEOUT)
            return "ok"

        return tool

    agents = {t: _agent(backend, tmp_path / t, tool_for(t)) for t in ("A", "B")}
    results: dict[str, Any] = {}
    threads = [
        threading.Thread(target=lambda t=tag: results.__setitem__(t, agents[t].run("task")))
        for tag in agents
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(_TIMEOUT)
    assert results == {"A": "done", "B": "done"}
    for tag in agents:
        capsule = _sole(tmp_path / tag)
        assert _tags(capsule) == [tag]
        assert _wire(capsule) != "scoped-truncated"
    assert _layers() == 0


def test_a_thread_the_tool_starts_by_itself_is_not_recorded(
    backend: Any, tmp_path: Path
) -> None:
    def tool() -> str:
        _native_thread(lambda: _llm("stray"))
        _llm("mine")
        return "ok"

    assert _agent(backend, tmp_path, tool).run("task") == "done"
    capsule = _sole(tmp_path)
    assert _tags(capsule) == ["mine"]
    assert _unattributed(capsule) == 1
    assert _wire(capsule) == "scoped-truncated"


def test_a_pool_that_existed_before_the_run_records_for_it(
    backend: Any, tmp_path: Path
) -> None:
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(lambda: None).result(_TIMEOUT)

        def tool() -> str:
            pool.submit(_llm, "pooled").result(_TIMEOUT)
            return "ok"

        _agent(backend, tmp_path, tool).run("task")
    capsule = _sole(tmp_path)
    assert _tags(capsule) == ["pooled"]
    assert _wire(capsule) == "installed"


def test_a_late_callback_cannot_change_the_finished_capsule(
    backend: Any, tmp_path: Path
) -> None:
    kept: list[contextvars.Context] = []

    def tool() -> str:
        kept.append(contextvars.copy_context())
        return "ok"

    _agent(backend, tmp_path, tool).run("task")
    capsule = _sole(tmp_path)
    before = _digest(capsule)
    kept[0].run(_llm, "late")
    assert _digest(capsule) == before


def test_an_abandoned_stream_releases_the_layer(backend: Any, tmp_path: Path) -> None:
    stream = _agent(backend, tmp_path, lambda: "ok").run("task", stream=True)
    next(stream)
    # The real library yields inside a ``finally``, so closing it mid-step raises "generator
    # ignored GeneratorExit" (smolagents 1.26.0), unguarded as well. What is tested is what the
    # guard leaves behind: the layer is released and the capsule exists.
    with contextlib.suppress(RuntimeError):
        stream.close()
    assert _layers() == 0
    _sole(tmp_path)
