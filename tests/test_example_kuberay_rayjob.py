"""examples/kuberay-rayjob: the job and its offline check run here against a stand-in for Ray.

The cluster itself is exercised only by scripts/kuberay_rayjob_smoke.sh. What is pinned here:
the driver's expected list matches what the adapter writes, the check refuses an incomplete
export and always says what is not covered, and the manifests ask for no privilege. For the
failure cases a real child process is killed; the mounts of the pods are stood in for.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import importlib.util
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "kuberay-rayjob"
SCRIPT = REPO / "scripts" / "kuberay_rayjob_smoke.sh"
NODES = ["node-a", "node-b"]


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"kuberay_rayjob_{name}", EXAMPLE / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Remote:
    """``ray.remote(function)``: runs at once, and again after a failure when asked to."""

    def __init__(self, ray: _Ray, func: Callable[..., Any], retries: int = 0) -> None:
        self._ray, self._func, self._retries, self._node = ray, func, retries, NODES[0]

    def options(self, scheduling_strategy: Any) -> _Remote:
        pinned = _Remote(self._ray, self._func, self._retries)
        pinned._node = scheduling_strategy.node_id
        return pinned

    def remote(self, *args: Any, **kwargs: Any) -> Any:
        before, self._ray.node = self._ray.node, self._node
        try:
            for left in range(self._retries, -1, -1):
                try:
                    return self._func(*args, **kwargs)
                except RuntimeError:
                    if not left:
                        raise
        finally:
            self._ray.node = before


class _Ray(types.ModuleType):
    __version__ = "0.0-stand-in"

    def __init__(self) -> None:
        super().__init__("ray")
        self.node = "head"
        self._tasks = itertools.count()

    def init(self) -> None: ...

    def is_initialized(self) -> bool:
        return True

    def get(self, value: Any) -> Any:
        return value

    def nodes(self) -> list[dict[str, Any]]:
        workers = [{"NodeID": n, "Alive": True, "Resources": {"CPU": 2.0}} for n in NODES]
        return [{"NodeID": "head", "Alive": True, "Resources": {}}, *workers]

    def get_runtime_context(self) -> Any:
        return types.SimpleNamespace(
            get_node_id=lambda: self.node, get_task_id=lambda: f"task-{next(self._tasks)}"
        )

    def remote(self, *args: Any, max_retries: int = 0, retry_exceptions: bool = False) -> Any:
        if not args:
            return lambda func: _Remote(self, func, max_retries if retry_exceptions else 0)
        if isinstance(args[0], type):
            cls = args[0]

            def create() -> Any:
                actor = cls()
                return types.SimpleNamespace(count=_Remote(self, actor.count))

            return types.SimpleNamespace(remote=create)
        return _Remote(self, args[0])


def _use_stand_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "ray", _Ray())
    util, strategies = types.ModuleType("ray.util"), types.ModuleType("strategies")
    strategies.NodeAffinitySchedulingStrategy = (  # type: ignore[attr-defined]
        lambda node_id, soft: types.SimpleNamespace(node_id=node_id, soft=soft)
    )
    monkeypatch.setitem(sys.modules, "ray.util", util)
    monkeypatch.setitem(sys.modules, "ray.util.scheduling_strategies", strategies)


@pytest.fixture
def export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """What the job leaves on the volume."""
    _use_stand_in(monkeypatch)
    monkeypatch.setenv("NOVA_RAYJOB_CAPSULES", str(tmp_path / "capsules"))
    _load("job").main()
    return tmp_path / "capsules"


def test_the_export_of_a_finished_job_passes(
    export: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    check = _load("check_export")
    assert check.main([str(export)]) == 0
    out = capsys.readouterr().out
    assert "OK: 8 operations, 9 attempts, all valid; written by 2 worker pods" in out
    assert all(f"- {item}" in out for item in check.NOT_COVERED)


def _expected(export: Path) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((export / "expected.json").read_text())
    return found


def _drop_a_capsule(export: Path) -> None:
    shutil.rmtree(sorted((export / "runs").iterdir())[0])


def _leave_one_unfinished(export: Path) -> None:
    next((export / "runs").glob("*/capsule.yaml")).unlink()


def _damage_one(export: Path) -> None:
    next((export / "runs").glob("*/trace.jsonl")).write_text("{not json\n")


def _expect_a_silent_node(export: Path) -> None:
    changed = _expected(export) | {"worker_nodes": [*NODES, "node-c"]}
    (export / "expected.json").write_text(json.dumps(changed))


def _expect_no_retry(export: Path) -> None:
    changed = _expected(export)
    for operation in changed["operations"]:
        operation["statuses"] = ["success"]
    (export / "expected.json").write_text(json.dumps(changed))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_drop_a_capsule, "the set of attempts is not the expected one"),
        (_leave_one_unfinished, "incomplete_capture"),
        (_damage_one, "nova validate"),
        (_expect_a_silent_node, "not from every worker pod"),
        (_expect_no_retry, "attempts ['failure', 'success'], expected ['success']"),
        (lambda e: (e / "expected.json").unlink(), "the export cannot be read"),
    ],
    ids=["dropped", "unfinished", "damaged", "silent-node", "other-attempts", "no-list"],
)
def test_an_export_with_a_gap_fails_and_still_names_the_limits(
    export: Path,
    capsys: pytest.CaptureFixture[str],
    change: Callable[[Path], None],
    message: str,
) -> None:
    change(export)
    check = _load("check_export")
    if change is not _damage_one:  # the other gaps are not about what is in a capsule
        check.validate = lambda _capsule: None
    assert check.main([str(export)]) == 1
    out = capsys.readouterr().out
    assert message in out and "OK:" not in out
    assert check.NOT_COVERED[0] in out


#: The first attempt of the ``killed`` task, in a process of its own. A Ray worker turns a
#: SIGTERM into SystemExit, so a pod that stops slowly can end the task that way.
_FIRST_ATTEMPT = """
import signal, sys
signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
import faults
from novafabric.adapters.ray_core import RayInvocation
faults.killed(nova_context=RayInvocation(sys.argv[1]))
"""


def _load_example(monkeypatch: pytest.MonkeyPatch, name: str) -> Any:
    """A module that imports its neighbour, as a script in that directory does."""
    monkeypatch.syspath_prepend(str(EXAMPLE))
    neighbours = ("job", "check_export", "check_faults")
    for neighbour in neighbours:
        monkeypatch.delitem(sys.modules, neighbour, raising=False)
    module = _load(name)
    for neighbour in neighbours:
        monkeypatch.delitem(sys.modules, neighbour, raising=False)
    return module


def _run_faults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: signal.Signals) -> Path:
    """What the failure job leaves on the volume when *stop* ends its first attempt."""
    _use_stand_in(monkeypatch)
    volume, small = tmp_path / "faults", tmp_path / "small"
    small.mkdir()
    (tmp_path / "a-file").touch()  # no directory can be made below it, by root neither
    monkeypatch.setenv("NOVA_RAYJOB_FAULTS", str(volume))
    monkeypatch.setenv("NOVA_RAYJOB_SMALL", str(small))
    monkeypatch.setenv("NOVA_RAYJOB_READ_ONLY", str(tmp_path / "a-file" / "runs"))
    faults = _load_example(monkeypatch, "faults")

    from novafabric.capture import capsule

    write = capsule.replace_capsule_file

    def no_space(directory: Path, *args: Any, **kwargs: Any) -> Any:
        if small in Path(directory).parents:
            raise OSError(errno.ENOSPC, "No space left on device")
        return write(directory, *args, **kwargs)

    def fill(store: Path) -> str:
        (store / faults.BALLAST).touch()
        monkeypatch.setattr(capsule, "replace_capsule_file", no_space)
        return "ENOSPC"

    killed = faults.killed

    def first_attempt_is_stopped(nova_context: Any) -> Any:
        path = [str(EXAMPLE), str(REPO / "src")]
        child = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", _FIRST_ATTEMPT, nova_context.logical_id],
            env={**os.environ, "PYTHONPATH": os.pathsep.join(path)},
        )
        try:
            deadline = time.monotonic() + 60
            while not faults.POD_TO_DELETE.exists():
                assert child.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            child.send_signal(stop)
            child.wait(timeout=60)
        finally:
            child.kill()
            child.wait()
        return killed(nova_context=nova_context)

    monkeypatch.setattr(faults, "write_error", lambda _directory: "EROFS")
    monkeypatch.setattr(faults, "fill", fill)
    monkeypatch.setattr(faults, "killed", first_attempt_is_stopped)
    faults.main()
    return volume


@pytest.mark.parametrize(
    ("stop", "first_attempt"),
    [(signal.SIGKILL, "an incomplete capsule"), (signal.SIGTERM, "a failure")],
)
def test_three_faults_lose_no_result_and_hide_no_loss(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stop: signal.Signals,
    first_attempt: str,
) -> None:
    left = _run_faults(tmp_path, monkeypatch, stop)
    assert _load_example(monkeypatch, "check_faults").main([str(left)]) == 0
    out = capsys.readouterr().out
    assert "OK: 3 faults, 3 results, no hidden loss (completeness: partial)" in out
    assert f"the first attempt is {first_attempt} that names its call" in out


def _forget_the_killed_attempt(left: Path) -> None:
    for run in (left / "runs").iterdir():
        if run.is_dir() and not (run / "capsule.yaml").exists():
            shutil.rmtree(run)


def _forget_which_call_was_killed(left: Path) -> None:
    for lock in (left / "runs").glob(".*.capture.lock"):
        lock.unlink()


def _forget_which_call_met_the_full_store(left: Path) -> None:
    for lock in (left / "full").glob(".*.capture.lock"):
        lock.unlink()


def _forget_the_retry(left: Path) -> None:
    for manifest in (left / "runs").glob("*/capsule.yaml"):
        shutil.rmtree(manifest.parent)


def _change_result(name: str) -> Callable[[Path], None]:
    def change(left: Path) -> None:
        expected = _expected(left)
        expected["operations"][name]["result"] = "none"
        (left / "expected.json").write_text(json.dumps(expected))

    return change


def test_a_hidden_loss_or_an_absent_fault_fails_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    good = _run_faults(tmp_path, monkeypatch, signal.SIGKILL)
    check = _load_example(monkeypatch, "check_faults")
    one_call = "not one interrupted and one successful attempt of one call"
    changes: list[tuple[Callable[[Path], None], str]] = [
        (_forget_the_killed_attempt, one_call),
        (_forget_which_call_was_killed, one_call),
        (_forget_the_retry, one_call),
        (_change_result("read-only"), "the read-only task saw none, not EROFS"),
        (_change_result("full"), "the full task saw none, not ENOSPC"),
        (lambda e: shutil.rmtree(next((e / "full").glob("[!.]*"))), "the full store did not leave"),
        (_forget_which_call_met_the_full_store, "the full store did not leave"),
        (lambda e: (e / "expected.json").unlink(), "the export cannot be read"),
    ]
    for number, (change, message) in enumerate(changes):
        bad = tmp_path / f"bad-{number}"
        shutil.copytree(good, bad)
        change(bad)
        capsys.readouterr()
        assert check.main([str(bad)]) == 1, message
        out = capsys.readouterr().out
        assert message in out and "OK:" not in out


def test_fill_stops_at_an_error_and_has_a_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    faults = _load_example(monkeypatch, "faults")
    monkeypatch.setattr(faults, "MAX_BALLAST", 65536)
    assert faults.fill(tmp_path) == "none"
    assert (tmp_path / faults.BALLAST).stat().st_size == 2 * 65536
    assert faults.write_error(tmp_path) == "none"
    assert faults.write_error(tmp_path / faults.BALLAST) == "ENOTDIR"


def test_the_guide_lists_the_same_limits() -> None:
    guide = (REPO / "docs/integrations/kuberay-rayjob.md").read_text()
    section = guide.split("## Not covered", 1)[1]
    listed = re.findall(r"^- (.+)$", section, flags=re.MULTILINE)
    assert listed == list(_load("check_export").NOT_COVERED)
    assert "(experimental)" in guide.splitlines()[0]


def _ray_job(name: str) -> dict[str, Any]:
    (job,) = yaml.safe_load_all((EXAMPLE / name).read_text())
    found: dict[str, Any] = job
    return found


def _ray_pods(job: dict[str, Any]) -> list[dict[str, Any]]:
    cluster = job["spec"]["rayClusterSpec"]
    groups = [cluster["headGroupSpec"], *cluster["workerGroupSpecs"]]
    return [group["template"]["spec"] for group in groups]


def _pod_specs() -> dict[str, Any]:
    head, worker = _ray_pods(_ray_job("rayjob.yaml"))
    faults_head, faults_worker = _ray_pods(_ray_job("faults-rayjob.yaml"))
    return {
        "head": head,
        "worker": worker,
        "faults-head": faults_head,
        "faults-worker": faults_worker,
        "export": yaml.safe_load((EXAMPLE / "export-pod.yaml").read_text())["spec"],
    }


@pytest.mark.parametrize("name", ["head", "worker", "faults-head", "faults-worker", "export"])
def test_a_pod_asks_for_no_privilege(name: str) -> None:
    pod = _pod_specs()[name]
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["runAsUser"] == 1000
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert not {"hostNetwork", "hostPID", "hostIPC"} & pod.keys()
    small = [{"emptyDir"}] if name.startswith("faults-") else []
    kinds = [set(v) - {"name"} for v in pod["volumes"]]
    assert kinds == [{"persistentVolumeClaim"}, *small]
    for container in pod["containers"]:
        context = container["securityContext"]
        assert context["allowPrivilegeEscalation"] is False
        assert context["capabilities"] == {"drop": ["ALL"]}
        assert "privileged" not in context
        assert not any("valueFrom" in e for e in container.get("env", []))


def test_the_failure_job_differs_only_in_its_name_entrypoint_and_stores() -> None:
    job, faults = _ray_job("rayjob.yaml"), _ray_job("faults-rayjob.yaml")
    assert job["spec"].pop("entrypoint").endswith("/job.py")
    assert faults["spec"].pop("entrypoint").endswith("/faults.py")
    assert faults["metadata"].pop("name") != job["metadata"].pop("name")
    pods = [*_ray_pods(faults)]
    if pods[0] is pods[1]:  # one YAML anchor, one object
        pods.pop()
    for pod in pods:
        (container,) = pod["containers"]
        assert container["volumeMounts"][1:] == [
            {"name": "capsules", "mountPath": "/capsules-ro", "readOnly": True},
            {"name": "small", "mountPath": "/small"},
        ]
        del container["volumeMounts"][1:]
        assert pod["volumes"].pop() == {
            "name": "small",
            "emptyDir": {"medium": "Memory", "sizeLimit": "4Mi"},
        }
    assert faults == job


def test_the_namespace_enforces_it_and_grants_no_role() -> None:
    kinds = {d["kind"]: d for d in yaml.safe_load_all((EXAMPLE / "namespace.yaml").read_text())}
    assert set(kinds) == {"Namespace", "ServiceAccount", "PersistentVolumeClaim"}
    labels = kinds["Namespace"]["metadata"]["labels"]
    assert labels["pod-security.kubernetes.io/enforce"] == "restricted"
    assert kinds["ServiceAccount"]["automountServiceAccountToken"] is False


def test_the_versions_agree() -> None:
    script = SCRIPT.read_text()
    guide = (REPO / "docs/integrations/kuberay-rayjob.md").read_text()
    (job,) = yaml.safe_load_all((EXAMPLE / "rayjob.yaml").read_text())
    ray = job["spec"]["rayClusterSpec"]["rayVersion"]
    assert f"FROM rayproject/ray:{ray}-py312-cpu@sha256:" in (EXAMPLE / "Dockerfile").read_text()
    kuberay = re.search(r'^KUBERAY_VERSION="(.+)"$', script, flags=re.MULTILINE)
    assert kuberay and f'KUBERAY_IMAGE_TAG="v{kuberay[1]}@sha256:' in script
    workflow = (REPO / ".github/workflows/helm-kind.yml").read_text()
    kind = re.search(r'^KIND_VERSION="(.+)"$', script, flags=re.MULTILINE)
    node = re.search(r'^KIND_NODE_IMAGE="kindest/node:v([\d.]+)(@.+)"$', script, flags=re.MULTILINE)
    assert kind and node
    assert f"version: {kind[1]}" in workflow and f"node:v{node[1]}{node[2]}" in workflow
    for version in (ray, kuberay[1], kind[1], node[1]):
        assert version in guide


def test_the_script_parses_and_names_its_files() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607
    script = SCRIPT.read_text()
    images = {c["image"] for pod in _pod_specs().values() for c in pod["containers"]}
    assert images == {"novafabric-rayjob:local"}
    assert 'IMAGE="novafabric-rayjob:local"' in script and 'NAMESPACE="nova-rayjob"' in script
    copied = re.search(r'"\$EXAMPLE"/\{(.+)\}', script)
    assert copied
    dockerfile = (EXAMPLE / "Dockerfile").read_text()
    assert all(name in dockerfile for name in copied[1].split(",") if name != "Dockerfile")
    named = re.findall(r"\$EXAMPLE/([\w-]+\.\w+)", script)
    assert {"faults-rayjob.yaml", "matrix-rayjob.yaml"} <= set(named)
    for name in [*named, *copied[1].split(",")]:
        assert (EXAMPLE / name).is_file(), name


# ── the failure matrix: the job's Ray Core parts and the judge, without a cluster ───


def _receipt(store: Path, request_id: str, chunks: list[Any]) -> None:
    """One real Ray Serve receipt: a handler that returns a stream, read as Serve reads it."""
    from novafabric.adapters.ray_serve import capture_request, flush

    async def body() -> Any:
        for chunk in chunks:
            if isinstance(chunk, BaseException):
                raise chunk
            yield chunk

    @capture_request("matrix-stream", data_dir=store, request_id=lambda: request_id)
    async def handler() -> Any:
        return types.SimpleNamespace(body_iterator=body())

    async def read() -> None:
        response = await handler()
        with contextlib.suppress(asyncio.CancelledError):
            async for _ in response.body_iterator:
                pass

    asyncio.run(read())
    assert flush()


def _interrupted_once(matrix: Any, monkeypatch: pytest.MonkeyPatch, name: str) -> dict[str, str]:
    """Run the job's fault task: the first attempt is stopped while it waits, as by SIGTERM."""

    def stopped(_seconds: float) -> None:
        raise SystemExit(1)

    # The example's own name for the module: patching ``time.sleep`` would stop every thread.
    clock = types.SimpleNamespace(sleep=stopped, monotonic=time.monotonic)
    monkeypatch.setattr(matrix, "time", clock)
    task = matrix.capture_task(name, data_dir=matrix.MATRIX / name)(matrix.interrupted)
    context = matrix.new_invocation()
    with pytest.raises(SystemExit):
        task(name, nova_context=context)
    return {"logical_id": context.logical_id, "ran_again_on": task(name, nova_context=context)}


@pytest.fixture
def matrix_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """What the matrix job leaves on the volume, when the cluster does what is expected."""
    _use_stand_in(monkeypatch)
    volume = tmp_path / "matrix"
    monkeypatch.setenv("NOVA_RAYJOB_MATRIX_DIR", str(volume))
    matrix = _load_example(monkeypatch, "matrix")
    monkeypatch.setattr(matrix, "CORE_TASKS", 3)
    for name in ("core", "serve", "evicted", "scaled-down"):
        (volume / name).mkdir(parents=True)
    results: dict[str, Any] = {"core": matrix.core(sys.modules["ray"])}
    _receipt(volume / "serve", "full", [b"x"])
    _receipt(volume / "serve", "hangup", [b"x", asyncio.CancelledError()])
    _receipt(volume / "serve", "seq-0", [b"x"])
    results["serve"] = {
        "client_saw": {"full": "complete", "hangup": "closed", "replica-cut": "broken: x"},
        "sent": {"seq": 1, "burst": 2},
        "written_after_ms": matrix.written_after(volume / "serve"),
    }
    results["faults"] = {
        name: _interrupted_once(matrix, monkeypatch, name) for name in ("evicted", "scaled-down")
    }
    (volume / "results.json").write_text(json.dumps(results))
    return volume


def test_the_matrix_check_passes_and_reports_what_it_saw(
    matrix_export: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _load_example(monkeypatch, "check_matrix").main([str(matrix_export)]) == 0
    out = capsys.readouterr().out
    assert "Ray Core: 3 tasks, 3 capsules when the results were back" in out
    assert "client left the stream: receipt [('partial', 'cancelled', 'stream_end')]" in out
    assert "the client saw 'broken: x'; no receipt" in out
    assert "seq: 1 receipts of 1 requests; written p50" in out
    assert "burst: 0 receipts of 2 requests; no lag measured" in out
    assert "worker pod evicted during a task" in out and "scaled-down during a task" in out


def _change_results(change: Callable[[dict[str, Any]], None]) -> Callable[[Path], None]:
    def apply(left: Path) -> None:
        results = json.loads((left / "results.json").read_text())
        change(results)
        (left / "results.json").write_text(json.dumps(results))

    return apply


def _remove_one(folder: str) -> Callable[[Path], None]:
    return lambda left: shutil.rmtree(sorted((left / folder).glob("[!.]*"))[0])


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_remove_one("core"), "core: not every call has its capsule"),
        (
            _change_results(lambda r: r["core"].update(present_at_return=2)),
            "core: 2 of 3 capsules were there",
        ),
        (lambda e: _receipt(e / "serve", "replica-cut", [b"x"]), "a cut stream is recorded as a"),
        (lambda e: _receipt(e / "serve", "full", [b"x"]), "more than one receipt"),
        (
            _change_results(lambda r: r["serve"]["client_saw"].update({"replica-cut": "complete"})),
            "did not cut the stream",
        ),
        (_remove_one("evicted"), "evicted: not one interrupted and one successful attempt"),
        (lambda e: (e / "results.json").unlink(), "the export cannot be read"),
    ],
    ids=["dropped", "late", "cut-success", "twice", "no-cut", "no-attempt", "no-results"],
)
def test_the_matrix_check_refuses_a_hidden_loss(
    matrix_export: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: Callable[[Path], None],
    message: str,
) -> None:
    check = _load_example(monkeypatch, "check_matrix")
    change(matrix_export)
    assert check.main([str(matrix_export)]) == 1
    out = capsys.readouterr().out
    assert message in out and "OK:" not in out


def test_the_matrix_job_differs_only_in_name_entrypoint_and_minimum() -> None:
    job, matrix = _ray_job("rayjob.yaml"), _ray_job("matrix-rayjob.yaml")
    assert job["spec"].pop("entrypoint").endswith("/job.py")
    assert matrix["spec"].pop("entrypoint").endswith("/matrix.py")
    assert matrix["metadata"].pop("name") != job["metadata"].pop("name")
    # Scaling one worker down needs a minimum below two.
    workers = matrix["spec"]["rayClusterSpec"]["workerGroupSpecs"][0]
    assert workers.pop("minReplicas") == 1
    assert job["spec"]["rayClusterSpec"]["workerGroupSpecs"][0].pop("minReplicas") == 2
    assert matrix == job

