"""``novafabric.adapters.ray_core`` (experimental). The live cases need Ray; the rest do not."""
from __future__ import annotations

import asyncio
import functools
import inspect
import json
import os
import pickle
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import jsonschema
import pytest
import yaml
from _loopback_provider import LoopbackProvider, load_exchanges
from _sealed_capsule import seal_home, verifies

from novafabric._capsule_incomplete import incomplete_capsule_kind
from novafabric.adapters import ray_core
from novafabric.adapters._capsule import begin_capture
from novafabric.adapters.ray_core import (
    EXTENSION_KEY,
    RayInvocation,
    capture_task,
    child_invocation,
    new_invocation,
)
from novafabric.capture.record_roles import logical_model_calls
from novafabric.evidence.ray_attempts import aggregate_ray_attempts

_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "src" / "novafabric" / "schemas" / "run-capsule.schema.json"
)


def _capsules(store: Path) -> dict[str, dict[str, Any]]:
    """Manifests by ``metadata.run_name``, each checked against the capsule schema."""
    schema = json.loads(_SCHEMA.read_text())
    found: dict[str, dict[str, Any]] = {}
    for path in sorted(store.glob("*/capsule.yaml")):
        manifest = yaml.safe_load(path.read_text())
        jsonschema.validate(manifest, schema)
        found[manifest["metadata"]["run_name"]] = manifest
    return found


def _the_unfinished_capsule(store: Path) -> Path:
    """The one capsule in *store* that NovaFabric reports as not finished."""
    (found,) = [d for d in store.iterdir() if d.is_dir() and incomplete_capsule_kind(d)]
    assert not (found / "capsule.yaml").exists()
    return found


def test_a_call_writes_one_capsule_and_returns_the_result(tmp_path: Path) -> None:
    @capture_task("double", data_dir=tmp_path)
    def double(x: int) -> int:
        return x * 2

    context = new_invocation()
    assert double(21, nova_context=context) == 42
    manifest = _capsules(tmp_path)["double"]
    assert manifest["status"] == "success"
    assert manifest["metadata"]["framework"] == "ray"
    facet = manifest["extensions"][EXTENSION_KEY]
    assert facet["logical_id"] == context.logical_id
    assert facet["logical_id_source"] == "caller"
    assert "parent_run_id" not in facet
    assert "process_invocation" not in manifest.get("facets", {})


def test_two_attempts_share_the_logical_id_and_not_the_run_id(tmp_path: Path) -> None:
    @capture_task("flaky", data_dir=tmp_path)
    def flaky() -> None:
        raise RuntimeError("boom")

    context = new_invocation()
    for _ in range(2):
        with pytest.raises(RuntimeError, match="boom"):
            flaky(nova_context=context)
    manifests = [yaml.safe_load(p.read_text()) for p in tmp_path.glob("*/capsule.yaml")]
    assert len({m["run_id"] for m in manifests}) == 2
    assert {m["status"] for m in manifests} == {"failure"}
    assert {m["extensions"][EXTENSION_KEY]["logical_id"] for m in manifests} == {
        context.logical_id
    }


def test_without_a_context_the_logical_id_is_marked_as_generated(tmp_path: Path) -> None:
    @capture_task("lonely", data_dir=tmp_path)
    def lonely() -> int:
        return 1

    lonely()
    lonely(nova_context="not a context")  # type: ignore[call-arg]
    facets = [
        yaml.safe_load(p.read_text())["extensions"][EXTENSION_KEY]
        for p in tmp_path.glob("*/capsule.yaml")
    ]
    assert [f["logical_id_source"] for f in facets] == ["generated_in_worker"] * 2


def test_nested_calls_link_to_the_parent_and_leave_no_context_behind(tmp_path: Path) -> None:
    @capture_task("child", data_dir=tmp_path)
    def child() -> int:
        return 1

    @capture_task("parent", data_dir=tmp_path)
    def parent() -> int:
        return child(nova_context=child_invocation())

    parent()
    manifests = _capsules(tmp_path)
    facet = manifests["child"]["extensions"][EXTENSION_KEY]
    assert facet["parent_run_id"] == manifests["parent"]["run_id"]
    assert facet["parent_resolution"] == "found_locally"
    assert child_invocation().parent_run_id is None


def test_a_parent_that_is_not_here_is_unresolved(tmp_path: Path) -> None:
    @capture_task("orphan", data_dir=tmp_path)
    def orphan() -> None:
        return None

    orphan(nova_context=new_invocation(parent_run_id="0" * 26))
    facet = _capsules(tmp_path)["orphan"]["extensions"][EXTENSION_KEY]
    assert facet["parent_resolution"] == "unresolved"


def test_async_success_and_cancellation(tmp_path: Path) -> None:
    @capture_task("quick", data_dir=tmp_path)
    async def quick() -> int:
        return 3

    @capture_task("stuck", data_dir=tmp_path)
    async def stuck() -> None:
        await asyncio.sleep(30)

    async def drive() -> None:
        assert await quick() == 3
        task = asyncio.ensure_future(stuck())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(drive())
    manifests = _capsules(tmp_path)
    assert manifests["quick"]["status"] == "success"
    assert manifests["stuck"]["status"] == "partial"


def test_an_unusable_store_does_not_block_the_task(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")

    @capture_task("anyway", data_dir=blocker / "store")
    def anyway() -> str:
        return "ran"

    assert anyway(nova_context=new_invocation()) == "ran"


def test_a_removed_working_directory_does_not_block_the_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()

    @capture_task("nowhere")
    def nowhere() -> str:
        return "ran"

    assert nowhere(nova_context=new_invocation()) == "ran"


def test_an_exception_that_cannot_be_printed_is_raised_unchanged(tmp_path: Path) -> None:
    class Unprintable(Exception):
        def __str__(self) -> str:
            raise RuntimeError("no text")

    raised = Unprintable()

    @capture_task("unprintable", data_dir=tmp_path)
    def unprintable() -> None:
        raise raised

    with (
        patch.dict(os.environ, {"NOVA_CAPTURE_LEVEL": "forensic"}),
        pytest.raises(Unprintable) as caught,
    ):
        unprintable()
    assert caught.value is raised
    manifest = _capsules(tmp_path)["unprintable"]
    assert manifest["status"] == "failure"
    assert manifest["error"]["type"] == "Unprintable"


@pytest.mark.parametrize("bad", ["", "abc", "0" * 27, "../" + "0" * 23])
def test_context_identifiers_are_bounded(bad: str) -> None:
    with pytest.raises(ValueError):
        RayInvocation(logical_id=bad)
    with pytest.raises(ValueError):
        new_invocation(parent_run_id=bad)


def _altered(**values: Any) -> RayInvocation:
    """An invocation as a worker can receive it: unpickling does not run its checks."""
    context = new_invocation()
    for name, value in values.items():
        object.__setattr__(context, name, value)
    received = pickle.loads(pickle.dumps(context))
    assert isinstance(received, RayInvocation)
    assert all(getattr(received, name) == value for name, value in values.items())
    return received


_ALTERED: list[dict[str, Any]] = [
    {"logical_id": "../../x"},
    {"logical_id": "A" * 100_000},
    {"logical_id": {"a": 1}},
    {"parent_run_id": "../.."},
    {"parent_run_id": "/"},
    {"parent_run_id": 7},
]


@pytest.mark.parametrize("values", _ALTERED, ids=lambda v: next(iter(v)))
def test_an_altered_context_is_ignored_and_the_call_still_runs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, values: dict[str, Any]
) -> None:
    @capture_task("altered", data_dir=tmp_path)
    def altered() -> int:
        return 1

    assert altered(nova_context=_altered(**values)) == 1  # type: ignore[call-arg]
    facet = _capsules(tmp_path)["altered"]["extensions"][EXTENSION_KEY]
    assert facet["logical_id_source"] == "generated_in_worker"
    RayInvocation(facet["logical_id"])  # of the right form
    assert "parent_run_id" not in facet and "parent_resolution" not in facet
    assert "not a valid RayInvocation" in caplog.text


def test_the_signature_ray_checks_accepts_the_context_argument() -> None:
    def actor_method(self: object, x: int, **extra: int) -> None:
        return None

    wrapped = capture_task()(actor_method)
    assert list(inspect.signature(wrapped).parameters) == [
        "self", "x", "nova_context", "extra",
    ]


def _as_ray_reads_a_method(cls: type, name: str) -> Any:
    """The function Ray 2.61.0 takes an actor method's signature and options from.

    ``_inject_tracing_into_class`` puts a ``functools.wraps`` wrapper on every method, then
    ``_ActorClassMethodMetadata.create`` follows ``inspect.unwrap`` to its end.
    """
    method = dict(inspect.getmembers(cls, inspect.isfunction))[name]

    @functools.wraps(method)
    def _resume_span(self: Any, *args: Any, **kwargs: Any) -> Any:
        return method(self, *args, **kwargs)

    return inspect.unwrap(_resume_span)


def _option(value: int) -> Callable[[Any], Any]:
    """``ray.method(num_returns=value)``: an attribute on the function it is given."""

    def annotate(method: Any) -> Any:
        method.__ray_num_returns__ = value
        return method

    return annotate


class _Base:
    @capture_task("inherited")
    def inherited(self, x: int) -> int:
        """Inherited doc."""
        return x


class _Actor(_Base):
    @capture_task("sync")
    def sync(self, x: int) -> int:
        return x

    @capture_task("coroutine")
    async def coroutine(self, x: int) -> int:
        return x

    @_option(2)
    @capture_task("above")
    def above(self, x: int) -> tuple[int, int]:
        return x, x

    @capture_task("below")
    @_option(2)
    def below(self, x: int) -> tuple[int, int]:
        return x, x


@pytest.mark.parametrize("name", ["inherited", "sync", "coroutine", "above", "below"])
def test_ray_accepts_the_context_on_an_actor_method(name: str) -> None:
    seen = _as_ray_reads_a_method(_Actor, name)
    signature = inspect.signature(seen)
    signature.bind(object(), 1, nova_context=new_invocation())
    signature.bind(object(), 1)
    with pytest.raises(TypeError):
        signature.bind(object(), 1, nova_contxt=None)
    assert inspect.iscoroutinefunction(seen) is (name == "coroutine")


@pytest.mark.parametrize("name", ["above", "below"])
def test_ray_sees_a_method_option_on_either_side_of_the_decorator(name: str) -> None:
    assert _as_ray_reads_a_method(_Actor, name).__ray_num_returns__ == 2


def test_the_decorated_function_keeps_its_name_doc_and_annotations() -> None:
    method = _Actor.inherited
    assert (method.__name__, method.__qualname__) == ("inherited", "_Base.inherited")
    assert (method.__module__, method.__doc__) == (__name__, "Inherited doc.")
    assert method.__annotations__ == {"x": "int", "return": "int"}


def test_generators_and_a_clashing_parameter_are_refused() -> None:
    def gen() -> Iterator[int]:
        yield 1

    def clash(nova_context: int) -> None:
        return None

    with pytest.raises(TypeError):
        capture_task()(gen)
    with pytest.raises(ValueError):
        capture_task()(clash)


def test_runtime_facts_keep_only_what_ray_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable() -> str:
        raise RuntimeError("no")

    context = SimpleNamespace(
        get_job_id=lambda: "01000000",
        get_node_id=unavailable,
        get_worker_id=lambda: "ab" * 28,
        get_task_id=lambda: None,
        get_actor_id=lambda: "cd" * 16,
    )
    fake = SimpleNamespace(is_initialized=lambda: True, get_runtime_context=lambda: context)
    monkeypatch.setitem(sys.modules, "ray", fake)
    assert ray_core._ray_facts() == {
        "job_id": "01000000", "worker_id": "ab" * 28, "actor_id": "cd" * 16,
    }


def test_importing_the_adapter_does_not_import_ray(tmp_path: Path) -> None:
    code = (
        "import sys, novafabric.adapters.ray_core; "
        "sys.exit(1 if 'ray' in sys.modules else 0)"
    )
    env = {**os.environ, "NOVAFABRIC_HOME": str(tmp_path)}
    done = subprocess.run([sys.executable, "-c", code], env=env, timeout=60)
    assert done.returncode == 0


def test_overlapping_async_calls_keep_their_own_context(tmp_path: Path) -> None:
    async def main() -> tuple[list[str | None], str | None]:
        both_in = asyncio.Event()
        inside = 0

        @capture_task("overlap", data_dir=tmp_path)
        async def overlap() -> str | None:
            nonlocal inside
            inside += 1
            if inside == 2:
                both_in.set()
            await asyncio.wait_for(both_in.wait(), 30)
            return child_invocation().parent_run_id

        seen = await asyncio.gather(overlap(), overlap())
        return list(seen), child_invocation().parent_run_id

    seen, afterwards = asyncio.run(main())
    manifests = [yaml.safe_load(p.read_text()) for p in tmp_path.glob("*/capsule.yaml")]
    assert len(manifests) == 2
    assert {m["run_id"] for m in manifests} == set(seen)
    assert not any("parent_run_id" in m["extensions"][EXTENSION_KEY] for m in manifests)
    assert afterwards is None


def test_a_process_that_dies_in_a_call_leaves_an_unfinished_capsule(tmp_path: Path) -> None:
    """What a dead actor process leaves, and what the next process on the store records."""
    code = (
        "import os, sys\n"
        "from novafabric.adapters.ray_core import capture_task\n"
        "@capture_task('call', data_dir=sys.argv[1])\n"
        "def call():\n"
        "    if sys.argv[2] == 'die':\n"
        "        os._exit(7)\n"
        "call()\n"
    )
    for argument, exit_code in (("die", 7), ("live", 0)):
        done = subprocess.run(
            [sys.executable, "-c", code, str(tmp_path), argument],
            capture_output=True, text=True, timeout=120,
        )
        assert done.returncode == exit_code, done.stderr
    unfinished = _the_unfinished_capsule(tmp_path)
    (manifest,) = _capsules(tmp_path).values()
    assert manifest["status"] == "success"
    assert manifest["run_id"] != unfinished.name
    facet = manifest["extensions"][EXTENSION_KEY]
    assert facet["logical_id_source"] == "generated_in_worker"
    assert "parent_run_id" not in facet


# ── live Ray ─────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def ray_cluster() -> Iterator[Any]:
    os.environ.setdefault("RAY_USAGE_STATS_ENABLED", "0")
    ray = pytest.importorskip("ray")
    ray.init(num_cpus=2, include_dashboard=False)
    try:
        yield ray
    finally:
        ray.shutdown()


def test_live_task_nested_task_and_actors(ray_cluster: Any, tmp_path: Path) -> None:
    ray = ray_cluster

    @ray.remote
    @capture_task("leaf", data_dir=tmp_path)
    def leaf() -> int:
        return 1

    @ray.remote
    @capture_task("root", data_dir=tmp_path)
    def root() -> int:
        return ray.get(leaf.remote(nova_context=child_invocation()))

    @ray.remote
    class Counter:
        def __init__(self) -> None:
            self.n = 0

        @capture_task("incr", data_dir=tmp_path)
        def incr(self) -> int:
            self.n += 1
            return self.n

    @ray.remote
    class Asyncer:
        @capture_task("aincr", data_dir=tmp_path)
        async def run(self) -> int:
            return 5

    assert ray.get(root.remote(nova_context=new_invocation())) == 1
    counter = Counter.remote()
    first, second = new_invocation(), new_invocation()
    assert ray.get(counter.incr.remote(nova_context=first)) == 1
    assert ray.get(counter.incr.remote(nova_context=second)) == 2
    assert ray.get(Asyncer.remote().run.remote()) == 5

    manifests = [yaml.safe_load(p.read_text()) for p in tmp_path.glob("*/capsule.yaml")]
    by_name: dict[str, list[dict[str, Any]]] = {}
    for manifest in manifests:
        by_name.setdefault(manifest["metadata"]["run_name"], []).append(manifest)
    (leaf_facet,) = [m["extensions"][EXTENSION_KEY] for m in by_name["leaf"]]
    assert leaf_facet["parent_run_id"] == by_name["root"][0]["run_id"]
    assert leaf_facet["ray"]["task_id"]
    incrs = [m["extensions"][EXTENSION_KEY] for m in by_name["incr"]]
    assert {f["logical_id"] for f in incrs} == {first.logical_id, second.logical_id}
    assert len({f["ray"]["actor_id"] for f in incrs}) == 1
    assert len(by_name["aincr"]) == 1


def test_live_every_kind_of_actor_method_takes_the_context(
    ray_cluster: Any, tmp_path: Path
) -> None:
    ray = ray_cluster

    # Defined here, so Ray has to pickle the classes and their wrappers by value.
    class Base:
        @capture_task("inherited", data_dir=tmp_path)
        def inherited(self, x: int) -> int:
            return x + 1

    @ray.remote
    class Plain(Base):
        @ray.method(num_returns=2)
        @capture_task("above", data_dir=tmp_path)
        def above(self, x: int, *, y: int = 0) -> tuple[int, int]:
            return x, y

        @capture_task("below", data_dir=tmp_path)
        @ray.method(num_returns=2)
        def below(self, x: int) -> tuple[int, int]:
            return x, x

        @capture_task("raises", data_dir=tmp_path)
        def raises(self) -> None:
            raise ValueError("boom")

    @ray.remote
    class Async(Base):
        @capture_task("coroutine", data_dir=tmp_path)
        async def coroutine(self, x: int) -> int:
            await asyncio.sleep(0)
            return x * 2

    @ray.remote(num_cpus=0)
    def through_a_handle(actor: Any, context: RayInvocation) -> int:
        return ray.get(actor.inherited.remote(10, nova_context=context))

    sent = {
        name: new_invocation()
        for name in ("inherited", "above", "below", "raises", "coroutine")
    }
    plain, other = Plain.remote(), Async.remote()
    assert ray.get(through_a_handle.remote(plain, sent["inherited"])) == 11
    assert ray.get(plain.above.remote(1, y=2, nova_context=sent["above"])) == [1, 2]
    assert ray.get(plain.below.remote(3, nova_context=sent["below"])) == [3, 3]
    with pytest.raises(ValueError, match="boom"):
        ray.get(plain.raises.remote(nova_context=sent["raises"]))
    assert ray.get(other.coroutine.remote(4, nova_context=sent["coroutine"])) == 8
    for method in (plain.below, other.coroutine):
        with pytest.raises(TypeError, match="unexpected keyword argument 'nova_contxt'"):
            method.remote(3, nova_contxt=new_invocation())

    manifests = _capsules(tmp_path)
    assert {
        name: m["extensions"][EXTENSION_KEY]["logical_id"] for name, m in manifests.items()
    } == {name: context.logical_id for name, context in sent.items()}
    assert {name for name, m in manifests.items() if m["status"] != "success"} == {"raises"}

    # The context stays optional.
    assert ray.get(plain.inherited.remote(1)) == 2
    assert ray.get(other.coroutine.remote(1)) == 2
    sources = [
        yaml.safe_load(p.read_text())["extensions"][EXTENSION_KEY]["logical_id_source"]
        for p in tmp_path.glob("*/capsule.yaml")
    ]
    assert sorted(sources) == ["caller"] * len(sent) + ["generated_in_worker"] * 2


def test_live_retry_keeps_the_logical_id(ray_cluster: Any, tmp_path: Path) -> None:
    ray = ray_cluster
    marker = tmp_path / "attempted"
    store = tmp_path / "store"

    @ray.remote(max_retries=1, retry_exceptions=True)
    @capture_task("once", data_dir=store)
    def once() -> str:
        if not marker.exists():
            marker.write_text("x")
            raise RuntimeError("first attempt")
        return "ok"

    context = new_invocation()
    assert ray.get(once.remote(nova_context=context)) == "ok"
    manifests = [yaml.safe_load(p.read_text()) for p in store.glob("*/capsule.yaml")]
    assert sorted(m["status"] for m in manifests) == ["failure", "success"]
    assert {m["extensions"][EXTENSION_KEY]["logical_id"] for m in manifests} == {
        context.logical_id
    }


def test_live_worker_crash_leaves_no_finished_capsule(ray_cluster: Any, tmp_path: Path) -> None:
    ray = ray_cluster

    @ray.remote(max_retries=0)
    @capture_task("crash", data_dir=tmp_path)
    def crash() -> None:
        os._exit(1)

    with pytest.raises(ray.exceptions.WorkerCrashedError):
        ray.get(crash.remote())
    assert list(tmp_path.glob("*/capsule.yaml")) == []


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_live_restarted_actor_starts_without_the_dead_ones_context(
    ray_cluster: Any, tmp_path: Path, kind: str
) -> None:
    ray = ray_cluster

    class Sync:
        def seen(self) -> tuple[int, str | None]:  # not captured
            return os.getpid(), child_invocation().parent_run_id

        @capture_task("work", data_dir=tmp_path)
        def work(self) -> int:
            return os.getpid()

        @capture_task("die", data_dir=tmp_path)
        def die(self) -> None:
            os._exit(1)

    class Async:
        async def seen(self) -> tuple[int, str | None]:  # not captured
            return os.getpid(), child_invocation().parent_run_id

        @capture_task("work", data_dir=tmp_path)
        async def work(self) -> int:
            await asyncio.sleep(0)
            return os.getpid()

        @capture_task("die", data_dir=tmp_path)
        async def die(self) -> None:
            await asyncio.sleep(0)
            os._exit(1)

    cls = Sync if kind == "sync" else Async
    actor = ray.remote(max_restarts=1, max_task_retries=0)(cls).remote()
    before, fatal, after = new_invocation(), new_invocation(), new_invocation()
    first_pid = ray.get(actor.work.remote(nova_context=before), timeout=60)
    with pytest.raises(ray.exceptions.RayActorError):
        ray.get(actor.die.remote(nova_context=fatal), timeout=60)

    # Calls sent while Ray restarts the actor may be refused; the wait is bounded.
    deadline = time.monotonic() + 60
    while True:
        try:
            second_pid, inherited = ray.get(actor.seen.remote(), timeout=60)
            break
        except ray.exceptions.ActorUnavailableError:
            assert time.monotonic() < deadline, "the actor did not come back"
            time.sleep(0.2)
    assert second_pid != first_pid
    assert inherited is None
    assert ray.get(actor.work.remote(), timeout=60) == second_pid
    assert ray.get(actor.work.remote(nova_context=after), timeout=60) == second_pid

    dead = _the_unfinished_capsule(tmp_path)
    manifests = [yaml.safe_load(p.read_text()) for p in tmp_path.glob("*/capsule.yaml")]
    assert [(m["metadata"]["run_name"], m["status"]) for m in manifests] == [
        ("work", "success")
    ] * 3
    assert dead.name not in {m["run_id"] for m in manifests}
    facets = [m["extensions"][EXTENSION_KEY] for m in manifests]
    assert not any("parent_run_id" in f for f in facets)
    (generated,) = [f for f in facets if f["logical_id_source"] == "generated_in_worker"]
    sent = {f["logical_id"]: f for f in facets if f["logical_id_source"] == "caller"}
    assert set(sent) == {before.logical_id, after.logical_id}
    assert generated["logical_id"] not in {
        before.logical_id, fatal.logical_id, after.logical_id
    }
    # The same actor, in another worker process.
    assert len({f["ray"]["actor_id"] for f in facets}) == 1
    old, new = sent[before.logical_id]["ray"], sent[after.logical_id]["ray"]
    assert old["worker_id"] != new["worker_id"] == generated["ray"]["worker_id"]


def test_live_call_rerun_after_an_actor_restart_keeps_the_logical_id(
    ray_cluster: Any, tmp_path: Path
) -> None:
    ray = ray_cluster
    marker = tmp_path / "attempted"
    store = tmp_path / "store"

    @ray.remote(max_restarts=1, max_task_retries=1)
    class Fragile:
        @capture_task("fragile", data_dir=store)
        def run(self) -> str:
            if not marker.exists():
                marker.write_text("x")
                os._exit(1)
            return "ok"

    context = new_invocation()
    assert ray.get(Fragile.remote().run.remote(nova_context=context), timeout=120) == "ok"
    dead = _the_unfinished_capsule(store)
    (manifest,) = _capsules(store).values()
    assert manifest["status"] == "success"
    assert manifest["run_id"] != dead.name
    facet = manifest["extensions"][EXTENSION_KEY]
    assert facet["logical_id"] == context.logical_id
    assert "parent_run_id" not in facet
    # The dead attempt is reported, not counted as an attempt that finished.
    report = aggregate_ray_attempts(
        [d for d in store.iterdir() if d.is_dir()],  # a dead capture also leaves a lock file
        expected_logical_ids=[context.logical_id],
    )
    assert report.completeness == "partial"
    assert [(r.name, r.reason) for r in report.rejected] == [(dead.name, "incomplete_capture")]
    assert [len(o.attempts) for o in report.operations] == [1]


def test_live_reused_async_actor_keeps_calls_apart(ray_cluster: Any, tmp_path: Path) -> None:
    ray = ray_cluster

    @ray.remote
    class Overlapping:
        def __init__(self) -> None:
            self.inside = 0

        @capture_task("overlap", data_dir=tmp_path)
        async def overlap(self) -> str | None:
            self.inside += 1
            for _ in range(3000):  # until both calls are inside, at most 30 s
                if self.inside == 2:
                    break
                await asyncio.sleep(0.01)
            else:
                raise TimeoutError("the two calls did not overlap")
            return child_invocation().parent_run_id

        async def seen(self) -> str | None:  # not captured
            return child_invocation().parent_run_id

    actor = Overlapping.remote()
    contexts = [new_invocation(), new_invocation()]
    seen = ray.get([actor.overlap.remote(nova_context=c) for c in contexts], timeout=120)
    assert ray.get(actor.seen.remote(), timeout=60) is None
    manifests = [yaml.safe_load(p.read_text()) for p in tmp_path.glob("*/capsule.yaml")]
    # Each call saw its own run, whichever of the two finished first.
    assert {
        m["extensions"][EXTENSION_KEY]["logical_id"]: m["run_id"] for m in manifests
    } == {c.logical_id: run_id for c, run_id in zip(contexts, seen, strict=True)}
    assert not any("parent_run_id" in m["extensions"][EXTENSION_KEY] for m in manifests)


def test_live_reused_task_worker_carries_no_context(ray_cluster: Any, tmp_path: Path) -> None:
    ray = ray_cluster

    @ray.remote
    @capture_task("reused", data_dir=tmp_path)
    def reused() -> int:
        return os.getpid()

    context = new_invocation()
    pids = [ray.get(reused.remote(nova_context=context), timeout=60)]
    # Ray picks the worker, so call until it gives the first one again (bounded).
    while len(pids) < 20 and pids.count(pids[0]) < 2:
        pids.append(ray.get(reused.remote(), timeout=60))
    assert pids.count(pids[0]) == 2, "Ray never reused the worker"
    manifests = [yaml.safe_load(p.read_text()) for p in tmp_path.glob("*/capsule.yaml")]
    facets = [m["extensions"][EXTENSION_KEY] for m in manifests]
    assert len(facets) == len({f["logical_id"] for f in facets}) == len(pids)
    assert [f["logical_id"] for f in facets if f["logical_id_source"] == "caller"] == [
        context.logical_id
    ]
    assert not any("parent_run_id" in f for f in facets)


def test_live_retried_parent_is_one_operation_and_its_lost_attempt_is_named(
    ray_cluster: Any, tmp_path: Path
) -> None:
    ray = ray_cluster
    marker = tmp_path / "attempted"
    store = tmp_path / "store"

    @ray.remote
    @capture_task("leaf", data_dir=store)
    def leaf() -> int:
        return 1

    @ray.remote(max_retries=1)
    @capture_task("root", data_dir=store)
    def root() -> str | None:
        context = child_invocation()
        ray.get(leaf.remote(nova_context=context))
        if not marker.exists():
            marker.write_text("x")
            os._exit(1)  # after its child has finished
        return context.parent_run_id

    context = new_invocation()
    finished_root = ray.get(root.remote(nova_context=context), timeout=180)
    lost = _the_unfinished_capsule(store)
    capsules = [d for d in store.iterdir() if d.is_dir()]
    report = aggregate_ray_attempts(capsules, expected_logical_ids=[context.logical_id])
    attempts = {o.logical_id: [a.run_id for a in o.attempts] for o in report.operations}
    assert attempts.pop(context.logical_id) == [finished_root]
    assert [len(runs) for runs in attempts.values()] == [1, 1]  # one leaf call per root attempt
    assert [(r.name, r.reason, r.logical_id) for r in report.rejected] == [
        (lost.name, "incomplete_capture", context.logical_id)
    ]
    assert report.missing_parent_run_ids == [lost.name]
    assert report.completeness == "partial"
    # The first leaf still names the lost attempt when its directory was never collected.
    collected = [d for d in capsules if d != lost]
    report = aggregate_ray_attempts(collected, expected_logical_ids=[context.logical_id])
    assert (report.rejected, report.completeness) == ([], "partial")
    assert report.missing_parent_run_ids == [lost.name]


def test_live_altered_context_is_ignored_in_the_worker(ray_cluster: Any, tmp_path: Path) -> None:
    ray = ray_cluster

    @ray.remote
    @capture_task("altered", data_dir=tmp_path)
    def altered() -> int:
        return 1

    sent = [new_invocation() for _ in range(2)]
    object.__setattr__(sent[0], "logical_id", "../../x")
    object.__setattr__(sent[1], "parent_run_id", "/")
    for context in sent:
        assert ray.get(altered.remote(nova_context=context), timeout=60) == 1
    manifests = [yaml.safe_load(p.read_text()) for p in tmp_path.glob("*/capsule.yaml")]
    facets = [m["extensions"][EXTENSION_KEY] for m in manifests]
    assert [f["logical_id_source"] for f in facets] == ["generated_in_worker"] * 2
    assert not any("parent_run_id" in f for f in facets)
    # What Ray says about the call does not come from the caller.
    assert all(f["ray"]["task_id"] and f["ray"]["job_id"] for f in facets)


def test_live_store_outage_is_a_named_gap(ray_cluster: Any, tmp_path: Path) -> None:
    ray = ray_cluster
    store, away = tmp_path / "store", tmp_path / "away"

    @ray.remote
    class Worker:
        @capture_task("work", data_dir=store)
        def work(self, n: int) -> int:
            return n

    worker = Worker.remote()  # one process that lives through the outage
    sent = [new_invocation() for _ in range(3)]
    assert ray.get(worker.work.remote(0, nova_context=sent[0]), timeout=60) == 0
    store.rename(away)
    store.write_text("not a directory")
    assert ray.get(worker.work.remote(1, nova_context=sent[1]), timeout=60) == 1
    store.unlink()
    away.rename(store)
    assert ray.get(worker.work.remote(2, nova_context=sent[2]), timeout=60) == 2

    capsules = [d for d in store.iterdir() if d.is_dir()]
    report = aggregate_ray_attempts(
        capsules, expected_logical_ids=[c.logical_id for c in sent]
    )
    assert report.completeness == "partial"
    assert report.missing_logical_ids == [sent[1].logical_id]
    assert [len(o.attempts) for o in report.operations] == [1, 1]


def test_live_capsule_sealed_in_the_worker_verifies_offline(
    ray_cluster: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ray = ray_cluster
    store, worker_home = tmp_path / "store", tmp_path / "worker-home"
    seal_home(worker_home, monkeypatch)
    # Only the worker gets the signing profile, so a seal can only have been made there.
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "reader-home"))

    @ray.remote(runtime_env={"env_vars": {"NOVAFABRIC_HOME": str(worker_home)}})
    @capture_task("sealed", data_dir=store)
    def sealed() -> int:
        return os.getpid()

    context = new_invocation()
    assert ray.get(sealed.remote(nova_context=context), timeout=120) != os.getpid()
    (capsule,) = [path.parent for path in store.glob("*/capsule.yaml")]

    # The reader has the capsule alone: no key, no seal log, no network.
    shutil.rmtree(worker_home)

    def refused(*_: Any) -> None:
        raise OSError("network refused by the test")

    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "getaddrinfo", refused)

    assert verifies(capsule)
    report = aggregate_ray_attempts([capsule], expected_logical_ids=[context.logical_id])
    assert report.completeness == "complete"
    (attempt,) = report.operations[0].attempts
    assert attempt.seal == "valid" and attempt.signer

    with (capsule / "env.lock").open("a") as lock:
        lock.write("# changed\n")
    assert not verifies(capsule)
    report = aggregate_ray_attempts([capsule], expected_logical_ids=[context.logical_id])
    assert [(r.reason, r.seal) for r in report.rejected] == [("invalid_seal", "evidence_modified")]
    assert (report.completeness, report.operations) == ("partial", [])


def test_live_model_call_in_a_task_is_recorded_once_in_the_workers_capsule(
    ray_cluster: Any, tmp_path: Path
) -> None:
    ray = ray_cluster
    tasks = ["first task", "second task"]
    with LoopbackProvider() as provider:
        provider.queue([load_exchanges("openai-compatible")["chat"]] * 3)
        base_url = f"{provider.base_url}/openai-compatible/v1"

        def ask(prompt: str) -> None:
            import openai

            openai.OpenAI(
                base_url=base_url, api_key="unused", max_retries=0
            ).chat.completions.create(
                model="mistral-small-latest", messages=[{"role": "user", "content": prompt}]
            )

        @ray.remote
        @capture_task("work", data_dir=tmp_path)
        def work(prompt: str) -> int:
            ask(prompt)
            return os.getpid()

        # The driver is captured too and makes its own call, so its capsule does record calls.
        @capture_task("driver", data_dir=tmp_path)
        def driver() -> list[int]:
            ask("driver")
            return [
                ray.get(work.remote(prompt, nova_context=child_invocation()), timeout=120)
                for prompt in tasks
            ]

        assert os.getpid() not in driver()
        sent = [request["body"]["messages"][0]["content"] for request in provider.requests]
    assert sent == ["driver", *tasks]

    recorded: list[tuple[str, list[str]]] = []
    run_ids: dict[str, str] = {}
    parents: list[str | None] = []
    for path in tmp_path.glob("*/capsule.yaml"):
        manifest = yaml.safe_load(path.read_text())
        name = manifest["metadata"]["run_name"]
        run_ids[name] = manifest["run_id"]
        if name == "work":
            parents.append(manifest["extensions"][EXTENSION_KEY].get("parent_run_id"))
        rows = (path.parent / "model-calls.jsonl").read_text().splitlines()
        # A call through an SDK may also leave rows for its HTTP attempts; those are not calls.
        calls = logical_model_calls([json.loads(row) for row in rows])
        assert manifest["model_call_count"] == len(calls)
        recorded.append((name, [c["gen_ai.request.messages"][0]["content"] for c in calls]))
    assert sorted(recorded) == [("driver", ["driver"]), *(("work", [prompt]) for prompt in tasks)]
    assert parents == [run_ids["driver"]] * 2


def test_live_driver_records_its_own_ray_ids_and_no_task(
    ray_cluster: Any, tmp_path: Path
) -> None:
    ray = ray_cluster

    @ray.remote
    @capture_task("work", data_dir=tmp_path)
    def work() -> int:
        return os.getpid()

    @capture_task("driver", data_dir=tmp_path)
    def driver() -> int:
        return ray.get(work.remote(nova_context=child_invocation()), timeout=120)

    assert driver() != os.getpid()
    here = ray.get_runtime_context()
    found = {name: m["extensions"][EXTENSION_KEY]["ray"] for name, m in _capsules(tmp_path).items()}
    # Exact: the driver runs no Ray task and is no actor, so its capsule names neither.
    assert found["driver"] == {
        "job_id": here.get_job_id(),
        "node_id": here.get_node_id(),
        "worker_id": here.get_worker_id(),
    }
    assert found["work"]["job_id"] == found["driver"]["job_id"]
    assert found["work"]["worker_id"] != found["driver"]["worker_id"]
    assert found["work"]["task_id"]


@pytest.mark.parametrize("kind", ["capture_task", "another adapter"])
def test_live_report_is_complete_only_with_the_drivers_capsule(
    ray_cluster: Any, tmp_path: Path, kind: str
) -> None:
    ray = ray_cluster

    @ray.remote
    @capture_task("work", data_dir=tmp_path)
    def work() -> None: ...

    sent: list[RayInvocation] = []

    def call_twice(parent_run_id: str | None) -> None:
        sent.extend(new_invocation(parent_run_id) for _ in range(2))
        ray.get([work.remote(nova_context=c) for c in sent], timeout=120)

    if kind == "capture_task":
        root = new_invocation()
        capture_task("driver", data_dir=tmp_path)(
            lambda: call_twice(child_invocation().parent_run_id)
        )(nova_context=root)
        operations = {root.logical_id, *(c.logical_id for c in sent)}
        driver_run_id = _capsules(tmp_path)["driver"]["run_id"]
    else:
        capture = begin_capture(framework="driver", run_name="driver", data_dir=tmp_path)
        call_twice(capture.run_id)
        capture.finish()
        operations = {c.logical_id for c in sent}  # a parent of another kind is not an attempt
        driver_run_id = capture.run_id

    assert [c.parent_run_id for c in sent] == [driver_run_id] * 2
    capsules = [path.parent for path in tmp_path.glob("*/capsule.yaml")]
    assert len(capsules) == 3

    report = aggregate_ray_attempts(capsules, expected_logical_ids=sorted(operations))
    assert (report.completeness, report.rejected) == ("complete", [])
    assert report.missing_parent_run_ids == []
    assert {o.logical_id for o in report.operations} == operations

    # The same workers' capsules without the driver's: the report names what is absent.
    workers = [c for c in capsules if c.name != driver_run_id]
    report = aggregate_ray_attempts(workers, expected_logical_ids=[c.logical_id for c in sent])
    assert report.completeness == "partial"
    assert report.missing_parent_run_ids == [driver_run_id]
    assert (report.missing_logical_ids, report.rejected) == ([], [])
