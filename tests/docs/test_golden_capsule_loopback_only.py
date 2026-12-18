"""The ``golden-capsule`` workload and oracles run with no network but loopback (#225).

The workload's own refusal of non-loopback URLs cannot prove that nothing else reaches out:
a library, or the engine under test, can open a connection of its own. So the CI steps run
inside a network namespace that holds a loopback interface and nothing else, where the kernel
refuses every outside connection. These tests pin that the steps use it, and run the wrapper.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = ROOT / "scripts" / "loopback_only.sh"
STEPS = (
    "EvidenceLab walkthrough from the wheel",
    "Replay fidelity oracles and the default-level replay limitation",
)


def _step_run(name: str) -> str:
    doc = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    (step,) = [
        s
        for s in doc["jobs"]["golden-capsule"]["steps"]
        if str(s.get("name", "")).startswith(name)
    ]
    return str(step["run"])


@pytest.mark.parametrize("name", STEPS)
def test_every_wheel_interpreter_call_runs_loopback_only(name: str) -> None:
    commands = re.sub(r"\\\n\s*", " ", _step_run(name)).splitlines()
    calls = [c.strip() for c in commands if '"$V/python"' in c]
    assert calls, f"{name}: no interpreter call found"
    for call in calls:
        assert call.startswith("./scripts/loopback_only.sh env -i "), call


def _can_isolate() -> bool:
    if not sys.platform.startswith("linux") or not shutil.which("unshare"):
        return False
    for probe in (
        ["unshare", "--user", "--map-root-user", "--net", "ip", "link", "set", "lo", "up"],
        ["sudo", "-n", "unshare", "--net", "true"],
    ):
        try:
            if subprocess.run(probe, capture_output=True, timeout=30, check=False).returncode == 0:
                return True
        except OSError:
            continue
    return False


needs_namespaces = pytest.mark.skipif(not _can_isolate(), reason="cannot make a network namespace")


def _run(*command: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(WRAPPER), *command], capture_output=True, text=True, timeout=120, check=False, **kwargs
    )


@needs_namespaces
def test_loopback_works_outside_does_not_and_the_user_is_unchanged() -> None:
    probe = (
        "import os, socket\n"
        "server = socket.create_server(('127.0.0.1', 0))\n"
        "socket.create_connection(server.getsockname(), timeout=5).close()\n"
        "try:\n"
        "    socket.create_connection(('192.0.2.1', 9), timeout=5)\n"
        "except OSError as exc:\n"
        "    print(os.getuid(), exc.errno)\n"
    )
    done = _run(sys.executable, "-c", probe)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [str(os.getuid()), str(__import__("errno").ENETUNREACH)]


@needs_namespaces
def test_the_commands_exit_code_and_arguments_come_through() -> None:
    done = _run("bash", "-c", 'printf "%s|" "$@"; exit 7', "_", "a b", "$HOME", "")
    assert (done.returncode, done.stdout) == (7, "a b|$HOME||"), done.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_the_command_does_not_run_when_no_namespace_can_be_made(tmp_path: Path) -> None:
    for tool in ("unshare", "sudo"):
        stub = tmp_path / tool
        stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)
    marker = tmp_path / "ran"
    done = _run("touch", str(marker), env={**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert done.returncode == 96, done.stderr
    assert "loopback_only: cannot make a network namespace" in done.stderr
    assert "nothing was run" in done.stderr
    assert not marker.exists()


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("name", STEPS)
def test_a_wrapper_that_cannot_isolate_fails_the_step(name: str, tmp_path: Path) -> None:
    """The job goes red, never green or skipped, when the isolation cannot be set up."""
    wrapper = tmp_path / "scripts" / "loopback_only.sh"
    wrapper.parent.mkdir()
    wrapper.write_text("#!/bin/sh\nexit 96\n", encoding="utf-8")
    wrapper.chmod(0o755)
    done = subprocess.run(
        ["bash", "-e", "-c", _step_run(name)],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 96, done.stdout + done.stderr


def test_the_isolated_steps_cannot_be_made_non_blocking_or_skipped() -> None:
    doc = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = doc["jobs"]["golden-capsule"]
    assert "continue-on-error" not in job
    for step in job["steps"]:
        if str(step.get("name", "")).startswith(STEPS):
            assert not {"continue-on-error", "if", "shell"} & set(step), step["name"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("path", ["unshare", "sudo -n unshare"])
def test_the_log_says_which_isolation_path_was_taken(path: str, tmp_path: Path) -> None:
    """A CI log must show how the runner was isolated. The tools are stubs, so both paths
    run on any host: each stub executes what follows ``--``, and ``ip`` reports no route."""
    passthrough = (
        '#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = -- ] && { shift; exec "$@"; }; shift; done\n'
    )
    stubs = {
        "unshare": passthrough if path == "unshare" else "#!/bin/sh\nexit 1\n",
        "sudo": passthrough,
        "setpriv": passthrough,
        "ip": '#!/bin/sh\n[ "$1 $2" = "route get" ] && exit 1\nexit 0\n',
    }
    for tool, script in stubs.items():
        (tmp_path / tool).write_text(script, encoding="utf-8")
        (tmp_path / tool).chmod(0o755)
    done = _run("echo", "ran", env={**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert (done.returncode, done.stdout) == (0, "ran\n"), done.stderr
    assert done.stderr.splitlines() == [f"loopback_only: isolated with {path}"]


def test_without_a_command_it_is_a_usage_error() -> None:
    done = _run()
    assert done.returncode == 64, done.stderr
