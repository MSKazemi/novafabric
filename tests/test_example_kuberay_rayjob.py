"""examples/kuberay-rayjob: the job and its offline check run here against a stand-in for Ray.

The cluster itself is exercised only by scripts/kuberay_rayjob_smoke.sh. What is pinned here:
the driver's expected list matches what the adapter writes, the check refuses an incomplete
export and always says what is not covered, and the manifests ask for no privilege.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import re
import shutil
import subprocess
import sys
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


@pytest.fixture
def export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """What the job leaves on the volume."""
    monkeypatch.setitem(sys.modules, "ray", _Ray())
    util, strategies = types.ModuleType("ray.util"), types.ModuleType("strategies")
    strategies.NodeAffinitySchedulingStrategy = (  # type: ignore[attr-defined]
        lambda node_id, soft: types.SimpleNamespace(node_id=node_id, soft=soft)
    )
    monkeypatch.setitem(sys.modules, "ray.util", util)
    monkeypatch.setitem(sys.modules, "ray.util.scheduling_strategies", strategies)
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


def test_the_guide_lists_the_same_limits() -> None:
    guide = (REPO / "docs/integrations/kuberay-rayjob.md").read_text()
    section = guide.split("## Not covered", 1)[1]
    listed = re.findall(r"^- (.+)$", section, flags=re.MULTILINE)
    assert listed == list(_load("check_export").NOT_COVERED)
    assert "(experimental)" in guide.splitlines()[0]


def _pod_specs() -> dict[str, Any]:
    (job,) = yaml.safe_load_all((EXAMPLE / "rayjob.yaml").read_text())
    cluster = job["spec"]["rayClusterSpec"]
    return {
        "head": cluster["headGroupSpec"]["template"]["spec"],
        "worker": cluster["workerGroupSpecs"][0]["template"]["spec"],
        "export": yaml.safe_load((EXAMPLE / "export-pod.yaml").read_text())["spec"],
    }


@pytest.mark.parametrize("name", ["head", "worker", "export"])
def test_a_pod_asks_for_no_privilege(name: str) -> None:
    pod = _pod_specs()[name]
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["runAsUser"] == 1000
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert not {"hostNetwork", "hostPID", "hostIPC"} & pod.keys()
    assert [set(v) - {"name"} for v in pod["volumes"]] == [{"persistentVolumeClaim"}]
    for container in pod["containers"]:
        context = container["securityContext"]
        assert context["allowPrivilegeEscalation"] is False
        assert context["capabilities"] == {"drop": ["ALL"]}
        assert "privileged" not in context
        assert not any("valueFrom" in e for e in container.get("env", []))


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
    for name in re.findall(r"\$EXAMPLE/([\w-]+\.\w+)", script):
        assert (EXAMPLE / name).is_file(), name
