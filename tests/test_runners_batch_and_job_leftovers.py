"""How the batch and Kubernetes runners end a run the cluster ended for them.

The schedulers and ``kubectl`` are stub commands on a private ``PATH``; no cluster is
contacted.
"""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import KubernetesRunner, LSFRunner, RunnerJobSpec, _poll
from novafabric.runners._pbs import PBSRunner

# Runs the submitted script at once; the job's logs go where its directives say.
SUBMIT = """#!/bin/bash
script=$(cat)
out=$(sed -n 's/^#{tag} -o //p' <<<"$script"); out=${{out//%J/42}}
err=$(sed -n 's/^#{tag} -e //p' <<<"$script"); err=${{err//%J/42}}
PBS_O_WORKDIR=$PWD bash <<<"$script" >"$out" 2>"$err"
echo '{answer}'
"""
NOT_FOUND = "echo 'Error from server (NotFound): jobs.batch \"x\" not found' >&2; exit 1"


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setattr(_poll.time, "sleep", lambda _s: None)

    def write(name: str, text: str) -> None:
        path = bin_dir / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    return write


def _spec(
    tmp_path: Path, command: list[str], *, timeout_s: float | None = 5, **options: object
) -> RunnerJobSpec:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    return RunnerJobSpec(
        run_id="01ABCDEFGHJKMNPQRSTVWXYZ12", capsule_dir=capsule, command=command, env={},
        timeout_s=timeout_s, runner_options={"poll_interval_s": 0.01, **options},
    )


def _batch(stub, *, pbs_status: int = 0) -> None:
    stub("qsub", SUBMIT.format(tag="PBS", answer="77.head"))
    stub("qstat", f"#!/bin/sh\necho 'job_state = F'\necho 'Exit_status = {pbs_status}'\n")
    stub("bsub", SUBMIT.format(tag="BSUB", answer="Job <42> is submitted to queue <normal>."))
    stub("bjobs", "#!/bin/sh\necho '42 me DONE normal'\n")


# --- Kubernetes -------------------------------------------------------------


def _kubectl(stub, tmp_path: Path, get_job: str) -> Path:
    """A ``kubectl`` that keeps the applied manifest and answers ``get job`` with *get_job*."""
    manifest = tmp_path / "manifest.json"
    stub("kubectl", f"""#!/bin/sh
echo "$1 $2" >> {tmp_path}/calls
case "$1 $2" in
  "apply -f") cat > {manifest}; exit 0 ;;
  "get job") {get_job} ;;
  "delete job") exit 0 ;;
esac
exit 1
""")
    return manifest


SUCCEEDED = "echo '{\"status\": {\"succeeded\": 1}}'; exit 0"


@pytest.mark.parametrize("as_string", [True, False])
def test_kubernetes_resources_reach_the_manifest_in_both_forms(
    stub, tmp_path: Path, as_string: bool
) -> None:
    manifest = _kubectl(stub, tmp_path, SUCCEEDED)
    resources = {"limits": {"memory": "1Gi"}}
    option = json.dumps(resources) if as_string else resources

    result = KubernetesRunner().run(
        _spec(tmp_path, ["true"], image="i", namespace="n", resources=option)
    )

    assert (result.exit_code, result.runner_status) == (0, "completed")
    pod = json.loads(manifest.read_text())["spec"]["template"]["spec"]
    assert pod["containers"][0]["resources"] == resources


@pytest.mark.parametrize("bad", ["memory=1Gi", '{"limits":', '["1Gi"]', '{"a":{},"a":{}}', ["x"]])
def test_kubernetes_resources_that_cannot_be_read_are_refused(
    stub, tmp_path: Path, bad: object
) -> None:
    manifest = _kubectl(stub, tmp_path, SUCCEEDED)

    result = KubernetesRunner().run(
        _spec(tmp_path, ["true"], image="i", namespace="n", resources=bad)
    )

    assert (result.exit_code, result.runner_status) == (127, "failed_setup")
    assert "resources" in (result.runner_error or "")
    assert not manifest.exists()


def test_a_deleted_kubernetes_job_ends_the_wait(stub, tmp_path: Path) -> None:
    _kubectl(stub, tmp_path, NOT_FOUND)

    result = KubernetesRunner().run(_spec(tmp_path, ["true"], image="i", namespace="n"))

    assert (result.exit_code, result.runner_status) == (1, "killed")
    assert "was deleted" in (result.runner_error or "")
    assert (tmp_path / "calls").read_text().count("get job\n") == 2


def test_one_not_found_answer_does_not_end_the_wait(stub, tmp_path: Path) -> None:
    seen = tmp_path / "seen"
    _kubectl(
        stub, tmp_path,
        f"if [ ! -e {seen} ]; then touch {seen}; {NOT_FOUND}; fi; {SUCCEEDED}",
    )

    result = KubernetesRunner().run(_spec(tmp_path, ["true"], image="i", namespace="n"))

    assert (result.exit_code, result.runner_status) == (0, "completed")


# --- PBS exit statuses ------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "said"),
    [
        (-24, "ncpus (burst) limit"), (-25, "ncpus (sum) limit"), (-26, "vmem limit"),
        (-27, "its mem limit"), (-28, "cput limit"), (-29, "walltime limit"),
        (-1, "could not run the job"), (-10, "could not run the job"),
        (-23, "could not run the job"), (-30, "could not run the job"),
    ],
)
def test_a_pbs_limit_kill_is_not_called_a_job_that_could_not_run(
    stub, tmp_path: Path, status: int, said: str
) -> None:
    _batch(stub, pbs_status=status)

    result = PBSRunner().run(_spec(tmp_path, ["true"]))

    assert (result.exit_code, result.runner_status) == (1, "killed")
    assert said in (result.runner_error or "")
    assert ("could not run" in (result.runner_error or "")) == ("could not run" in said)


# --- PYTHONPATH -------------------------------------------------------------


@pytest.mark.parametrize("runner", [PBSRunner, LSFRunner])
def test_an_unset_pythonpath_does_not_add_the_working_directory(
    stub, tmp_path: Path, runner: Any
) -> None:
    _batch(stub)
    probe = "import os, sys; print(os.environ['PYTHONPATH'], os.getcwd() in sys.path[1:])"
    spec = _spec(tmp_path, [sys.executable, "-S", "-c", probe])

    assert runner().run(spec).stdout == f"{spec.capsule_dir} False\n".encode()


@pytest.mark.parametrize("runner", [PBSRunner, LSFRunner])
def test_a_pythonpath_with_a_space_stays_behind_the_loader(
    stub, tmp_path: Path, runner: Any
) -> None:
    _batch(stub)
    spec = _spec(
        tmp_path, ["sh", "-c", 'echo "$PYTHONPATH"'], extra_env={"PYTHONPATH": "/a b:/c"}
    )

    assert runner().run(spec).stdout == f"{spec.capsule_dir}:/a b:/c\n".encode()


# --- LSF: a state that cannot be read ----------------------------------------


class _Lsf:
    """``bjobs`` answers *states* by time (``None``: job not found); each sleep is 600 s."""

    def __init__(self, state_at: Any) -> None:
        self.state_at, self.now, self.killed_at = state_at, 0.0, -1.0

    def run(self, argv: list[str], **_k: Any) -> subprocess.CompletedProcess[bytes]:
        if argv[0] == "bsub":
            return subprocess.CompletedProcess(argv, 0, b"Job <42> is submitted", b"")
        if argv[0] == "bkill":
            self.killed_at = self.now
            raise subprocess.CalledProcessError(255, argv)  # "No matching job found"
        state = self.state_at(self.now)
        if state is None:
            return subprocess.CompletedProcess(argv, 255, b"", b"Job <42> is not found")
        return subprocess.CompletedProcess(argv, 0, f"42 me {state} normal".encode(), b"")

    def sleep(self, _seconds: float) -> None:
        self.now += 600.0

    def result(self, tmp_path: Path) -> Any:
        with (
            patch("subprocess.run", side_effect=self.run),
            patch("time.sleep", side_effect=self.sleep),
            patch("time.monotonic", side_effect=lambda: self.now),
        ):
            return LSFRunner().run(_spec(tmp_path, ["true"], timeout_s=None, walltime="72:00"))


def test_an_lsf_job_that_can_no_longer_be_read_ends_the_wait(tmp_path: Path) -> None:
    lsf = _Lsf(lambda now: "RUN" if now == 0 else None)

    result = lsf.result(tmp_path)

    assert (result.exit_code, result.runner_status) == (124, "timeout")
    assert lsf.killed_at == 4200.0  # read at 0, unreadable from 600 for 3600 s
    assert result.runner_metadata["final_state"] == "UNKNOWN"
    assert result.runner_metadata["last_state_read"] == "RUN"
    assert "outcome is unknown and it may still be running" in str(result.runner_error)


def test_an_lsf_outage_shorter_than_the_limit_does_not_end_the_wait(tmp_path: Path) -> None:
    # Unreadable for 3000 s twice, readable once in between, then done.
    lsf = _Lsf(lambda now: "DONE" if now >= 7200 else "RUN" if now in (0, 3600) else None)

    result = lsf.result(tmp_path)

    assert (result.exit_code, result.runner_status) == (0, "completed")
    assert lsf.killed_at == -1.0
