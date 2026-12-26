"""examples/k8s-in-pod-capture: the Jobs' own commands run here as local processes.

The cluster itself is exercised only by scripts/k8s_in_pod_kind_smoke.sh. What is pinned here:
the two workloads leave what the offline check expects, the check refuses an export with a gap
or a leak and always says what is not covered, and the manifests ask for no privilege.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("mcp")
pytest.importorskip("openai")

# One xdist worker, so the module-scoped demo run happens once and not once per worker.
pytestmark = pytest.mark.xdist_group("example-k8s-in-pod-capture")

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "k8s-in-pod-capture"
SCRIPT = REPO / "scripts" / "k8s_in_pod_kind_smoke.sh"
README = EXAMPLE / "README.md"
IMAGE = "novafabric-in-pod:local"
#: Made up, and in two pieces so that no secret scanner reports this file.
KEY = "sk-" + "0123456789abcdef" * 2
JOBS = ("agent", "not-python")


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"in_pod_{name}", EXAMPLE / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _documents(name: str) -> list[dict[str, Any]]:
    return list(yaml.safe_load_all((EXAMPLE / name).read_text()))


def _job_pod(job: str) -> dict[str, Any]:
    ((document),) = _documents(f"{job}-job.yaml")
    spec: dict[str, Any] = document["spec"]["template"]["spec"]
    return spec


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def _wait_for(port: int, server: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 60
    while True:
        assert server.poll() is None and time.monotonic() < deadline
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            time.sleep(0.1)


def _run_the_jobs(tmp: Path) -> Path:
    """What the script exports, with this machine's processes in place of the pods."""
    export, seal = tmp / "export", tmp / "seal"
    (export / "logs").mkdir(parents=True)
    (export / "work").mkdir()
    (tmp / "key").write_text(KEY)
    made = CliRunner().invoke(app, ["seal", "init", "--home", str(seal)])
    assert made.exit_code == 0, made.output
    shutil.copy(seal / "keys/novaseal/ca.crt.pem", export / "ca.crt.pem")
    paths = {
        "/opt/example": EXAMPLE, "/run/nova-seal": seal / "keys/novaseal", "/work": export / "work",
    }  # fmt: skip

    def local(text: str) -> str:
        # In one pass: a path of this machine may itself contain "/work", as in "/worktrees".
        return re.sub("|".join(paths), lambda found: str(paths[found[0]]), text)

    (tmp / "novaseal.yaml").write_text(local((EXAMPLE / "novaseal.yaml").read_text()))

    model, tools = _free_port(), _free_port()
    here = {
        "MODEL_HOST": "127.0.0.1", "MODEL_PORT": str(model), "MODEL_KEY_FILE": str(tmp / "key"),
        "TOOLS_URL": f"http://127.0.0.1:{tools}/mcp", "TOOLS_PORT": str(tools),
        "NOVAFABRIC_SEAL_CONFIG": str(tmp / "novaseal.yaml"),
    }  # fmt: skip
    # conftest.py keeps NOVAFABRIC_* and HOME of the tests away from the user's own.
    base = {**os.environ, "PYTHONPATH": str(REPO / "src")}
    programs = {"python": [sys.executable], "nova": [sys.executable, "-m", "novafabric.cli.main"]}

    def command(words: list[str]) -> list[str]:
        found: list[str] = []
        for word in words:
            found += programs.get(word, [local(word)])
        return found

    servers = []
    try:
        for container in _documents("stand-ins.yaml")[0]["spec"]["containers"]:
            with (export / "logs" / f"stand-ins-{container['name']}.log").open("wb") as log:
                servers.append(subprocess.Popen(  # noqa: S603
                    command(container["command"]), env={**base, **here}, stdout=log, stderr=log,
                ))
        for port, server in zip((model, tools), servers, strict=True):
            _wait_for(port, server)
        for job in JOBS:
            (container,) = _job_pod(job)["containers"]
            env = {e["name"]: local(e["value"]) for e in container["env"]} | here
            with (export / "logs" / f"{job}.log").open("wb") as log:
                done = subprocess.run(  # noqa: S603
                    command(container["command"]), env={**base, **env}, stdout=log, stderr=log,
                    timeout=180, check=False,
                )
            assert done.returncode == 0, (export / "logs" / f"{job}.log").read_text()
    finally:
        for server in servers:
            server.kill()
            server.wait()
    (export / "objects.json").write_text(json.dumps([_job_pod(job) for job in JOBS]))
    # Only a pod has these rights. That the agent looks for them is a test of its own.
    facts = {"uid": 1000, **_load("check_export").RIGHTS}
    (export / "work" / "facts.json").write_text(json.dumps(facts))
    return export


@pytest.fixture(scope="module")
def good(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    yield _run_the_jobs(tmp_path_factory.mktemp("in-pod"))


def _check(export: Path, key: Path) -> int:
    code: int = _load("check_export").main([str(export), "--key-file", str(key)])
    return code


def test_what_the_two_jobs_leave_passes(good: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _check(good, good.parent / "key") == 0
    out = capsys.readouterr().out
    assert "OK: the agent's model call and tool call are recorded" in out
    assert all(f"- {item}" in out for item in _load("check_export").NOT_COVERED)


def _append(name: str, text: str) -> Callable[[Path], None]:
    def change(export: Path) -> None:
        with (export / name).open("a") as handle:
            handle.write(text)

    return change


def _facts(**changed: Any) -> Callable[[Path], None]:
    def change(export: Path) -> None:
        path = export / "work" / "facts.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | changed))

    return change


def _capsule(export: Path, job: str) -> Path:
    (manifest,) = (export / "work" / "capsules" / job).glob("*/capsule.yaml")
    return manifest.parent


def _edit_manifest(job: str, old: str, new: str) -> Callable[[Path], None]:
    def change(export: Path) -> None:
        manifest = _capsule(export, job) / "capsule.yaml"
        assert old in manifest.read_text()
        manifest.write_text(manifest.read_text().replace(old, new))

    return change


def _empty_the_tool_calls(export: Path) -> None:
    (_capsule(export, "agent") / "tool-calls.jsonl").write_text("")


GAPS: dict[str, tuple[Callable[[Path], None], str]] = {
    "agent-lost": (lambda e: shutil.rmtree(_capsule(e, "agent")), "agent_problems: cannot be read"),
    "never-finished": (
        lambda e: (_capsule(e, "not-python") / "capsule.yaml").unlink(),
        "not_python_problems: cannot be read",
    ),
    "edited": (_edit_manifest("agent", "status: success", "status: partial"), "nova verify"),
    "no-hook-named": (_edit_manifest("agent", "openai", "nothing"), "no openai hook"),
    "zero-reads-as-none": (
        _edit_manifest("not-python", "wire_capture: not-reported", "other: x"),
        "the coverage report does not name the gap",
    ),
    "no-tool-record": (_empty_the_tool_calls, "tool-calls.jsonl does not hold PRIVATE-ARGUMENT"),
    "prompt-in-log": (_append("logs/agent.log", "PRIVATE-PROMPT"), "PRIVATE-PROMPT is in logs/"),
    "key-in-log": (_append("logs/stand-ins-model.log", KEY), "the model key is in logs/"),
    "key-in-object": (_append("objects.json", KEY), "the model key is in objects.json"),
    "key-on-volume": (_append("work/nova-note", KEY), "the model key is in work/nova-note"),
    "log-empty": (lambda e: (e / "logs/agent.log").write_text(""), "agent.log is not the log"),
    "call-not-made": (lambda e: (e / "logs/stand-ins-model.log").write_text(""), "(0, 1)"),
    "root": (_facts(uid=0), "the agent ran as root"),
    "writable-root": (_facts(write_to_root="none"), "expected {'write_to_root': 'EROFS'"),
    "token": (_facts(service_account_token=True), "'service_account_token': True"),
}


@pytest.mark.parametrize("name", GAPS)
def test_an_export_with_a_gap_fails_and_still_names_the_limits(
    good: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    change, message = GAPS[name]
    shutil.copytree(good, tmp_path / "bad")
    change(tmp_path / "bad")
    check = _load("check_export")
    if message != "nova verify":  # which would refuse most of these for the changed seal
        check._nova_accepts = lambda *_: []
    assert check.main([str(tmp_path / "bad"), "--key-file", str(good.parent / "key")]) == 1
    out = capsys.readouterr().out
    assert message in out and "OK:" not in out
    assert check.NOT_COVERED[0] in out


def test_a_key_file_that_is_empty_is_not_a_pass(good: Path, tmp_path: Path) -> None:
    (tmp_path / "key").write_text("")
    assert _load("check_export").leak_problems(good, "") != []
    assert _check(good, tmp_path / "key") == 1


def test_the_agent_reports_the_rights_the_check_asks_for() -> None:
    rights = _load("agent").rights()
    assert set(rights) == {"uid", *_load("check_export").RIGHTS}
    assert rights["uid"] == os.getuid()
    assert re.fullmatch(r"E[A-Z]+|none", rights["write_to_root"])


def _pod_specs() -> dict[str, Any]:
    return {
        "agent": _job_pod("agent"),
        "not-python": _job_pod("not-python"),
        "stand-ins": _documents("stand-ins.yaml")[0]["spec"],
        "export": _documents("export-pod.yaml")[0]["spec"],
    }


@pytest.mark.parametrize("name", ["agent", "not-python", "stand-ins", "export"])
def test_a_pod_asks_for_no_privilege(name: str) -> None:
    pod = _pod_specs()[name]
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["runAsUser"] == 1000
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert not {"hostNetwork", "hostPID", "hostIPC"} & pod.keys()
    assert not any("hostPath" in volume for volume in pod.get("volumes", []))
    for container in pod["containers"]:
        assert container["image"] == IMAGE and container["imagePullPolicy"] == "Never"
        assert container["securityContext"] == {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        }
        assert not any("valueFrom" in e for e in container.get("env", []))
        writable = [m["name"] for m in container.get("volumeMounts", []) if not m.get("readOnly")]
        assert writable == (["work"] if name in JOBS else [])


def test_the_two_jobs_differ_only_in_their_name_and_workload() -> None:
    (agent,), (other,) = (_documents(f"{job}-job.yaml") for job in JOBS)
    commands = []
    for job in (agent, other):
        name = job["metadata"].pop("name")
        (container,) = job["spec"]["template"]["spec"]["containers"]
        command = container.pop("command")
        assert command[:5] == ["nova", "capture", "--output-dir", f"/work/capsules/{name}", "--"]
        commands.append(command[5:])
    assert commands == [["python", "/opt/example/agent.py"], ["bash", "/opt/example/call_model.sh"]]
    assert agent == other


def test_the_namespace_enforces_it_and_grants_no_role() -> None:
    kinds = {d["kind"]: d for d in _documents("namespace.yaml")}
    assert set(kinds) == {"Namespace", "ServiceAccount", "PersistentVolumeClaim"}
    labels = kinds["Namespace"]["metadata"]["labels"]
    assert labels["pod-security.kubernetes.io/enforce"] == "restricted"
    assert kinds["ServiceAccount"]["automountServiceAccountToken"] is False


def test_the_private_text_is_what_the_programs_use() -> None:
    programs = "".join(
        (EXAMPLE / name).read_text() for name in ("agent.py", "call_model.sh", "stand_ins.py")
    )
    assert set(re.findall(r"PRIVATE-[A-Z]+", programs)) == set(_load("check_export").PRIVATE_TEXT)


def test_the_readme_lists_the_same_limits() -> None:
    readme = README.read_text()
    section = readme.split("## Not covered", 1)[1]
    assert re.findall(r"^- (.+)$", section, flags=re.MULTILINE) == list(
        _load("check_export").NOT_COVERED
    )
    assert "(experimental)" in readme.splitlines()[0]


def test_the_script_parses_and_names_its_files_and_versions() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607
    subprocess.run(["bash", "-n", str(EXAMPLE / "call_model.sh")], check=True)  # noqa: S603, S607
    script = SCRIPT.read_text()
    assert f'IMAGE="{IMAGE}"' in script and 'NAMESPACE="nova-in-pod"' in script
    copied = re.search(r'"\$EXAMPLE"/\{(.+)\}', script)
    assert copied
    dockerfile = (EXAMPLE / "Dockerfile").read_text()
    assert all(name in dockerfile for name in copied[1].split(",") if name != "Dockerfile")
    jobs = [f"{job}-job.yaml" for job in re.findall(r"^run_job ([\w-]+)$", script, re.MULTILINE)]
    assert jobs == [f"{job}-job.yaml" for job in JOBS]
    named = re.findall(r"\$EXAMPLE/([\w-]+\.\w+)", script)
    for name in [*named, *copied[1].split(","), *jobs]:
        assert (EXAMPLE / name).is_file(), name
    workflow = (REPO / ".github/workflows/helm-kind.yml").read_text()
    kind = re.search(r'^KIND_VERSION="(.+)"$', script, flags=re.MULTILINE)
    node = re.search(r'^KIND_NODE_IMAGE="(.+)"$', script, flags=re.MULTILINE)
    assert kind and f"version: {kind[1]}" in workflow
    assert node and node[1] in workflow


def test_the_image_installs_only_hashed_dependencies_and_the_local_wheel() -> None:
    """What is downloaded is checked against uv.lock; only the wheel built here has no hash."""
    dockerfile = (EXAMPLE / "Dockerfile").read_text().replace("\\\n", " ")
    installs = re.findall(r"pip install ([^&\n]+)", dockerfile)
    assert installs
    for install in installs:
        local_wheel = "--no-deps" in install and install.rstrip().endswith(".whl")
        assert "--require-hashes" in install or local_wheel, install
    assert "pip check" in dockerfile  # --no-deps must not leave a dependency out
    export = re.search(r"uv export (.+)", SCRIPT.read_text().replace("\\\n", " "))
    assert export and "--locked" in export[1] and "--no-hashes" not in export[1]
