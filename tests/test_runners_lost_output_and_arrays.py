"""Lost job output is recorded, and one capture never becomes a job array."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from novafabric.capture.orchestrator import _capture_surface
from novafabric.runners import _poll
from novafabric.runners._kubernetes import KubernetesRunner
from novafabric.runners._lsf import LSFRunner
from novafabric.runners._pbs import PBSRunner
from novafabric.runners._slurm import SlurmRunner
from novafabric.runners._types import RunnerJobSpec

RUN_ID = "01ABCDEFGH"


def _stub(directory: Path, name: str, body: str) -> str:
    path = directory / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


def _spec(capsule: Path, **options: object) -> RunnerJobSpec:
    capsule.mkdir(exist_ok=True)
    return RunnerJobSpec(
        run_id=RUN_ID, command=["true"], capsule_dir=capsule, env={},
        runner_options={"partition": "p", **options}, timeout_s=30,
    )


def _slurm(tmp_path: Path, sbatch: str) -> SlurmRunner:
    return SlurmRunner(
        sbatch_bin=_stub(tmp_path, "sbatch", sbatch),
        scontrol_bin=_stub(tmp_path, "scontrol", 'echo "JobState=COMPLETED ExitCode=0:0"\n'),
        sacct_bin=_stub(tmp_path, "sacct", "exit 1\n"),
    )


@pytest.mark.parametrize("written", [False, True])
def test_slurm_records_a_log_that_never_appears(tmp_path, monkeypatch, written):
    monkeypatch.setattr(_poll, "jittered_sleep", lambda _interval: None)
    monkeypatch.delenv("SBATCH_ARRAY_INX", raising=False)
    capsule = tmp_path / "capsule"
    logs = f": > {capsule}/slurm-7.out; : > {capsule}/slurm-7.err; " if written else ""
    result = _slurm(tmp_path, f"cat >/dev/null; {logs}echo 7\n").run(_spec(capsule))

    assert result.exit_code == 0
    gaps = _capture_surface(SlurmRunner(), result.runner_metadata, None, started=True, calls_recorded=False)
    assert gaps.get("workload_output") == (None if written else "incomplete")
    assert (b"output not captured" in result.stderr) is not written


def test_slurm_refuses_to_submit_an_array(tmp_path, monkeypatch):
    monkeypatch.setenv("SBATCH_ARRAY_INX", "0-3")
    runner = _slurm(tmp_path, f"cat >/dev/null; : > {tmp_path}/submitted; echo 7\n")
    result = runner.run(_spec(tmp_path / "capsule"))

    assert result.runner_status == "failed_setup"
    assert "SBATCH_ARRAY_INX" in result.runner_error
    assert not (tmp_path / "submitted").exists()


@pytest.mark.parametrize("logs_exit", [0, 1])
def test_kubernetes_records_a_failed_log_read(tmp_path, logs_exit):
    kubectl = _stub(tmp_path, "kubectl", f"""case "$1" in
apply) cat >/dev/null;;
get) if [ "$2" = job ]; then echo '{{"status":{{"succeeded":1}}}}'; else printf 'pod-1\\t'; fi;;
logs) echo hello; echo problem >&2; exit {logs_exit};;
esac
""")
    spec = _spec(tmp_path / "capsule", image="i", namespace="n")
    del spec.runner_options["partition"]  # a SLURM option, which Kubernetes refuses
    result = KubernetesRunner(kubectl_bin=kubectl).run(spec)

    gaps = _capture_surface(KubernetesRunner(), result.runner_metadata, None, started=True, calls_recorded=False)
    assert gaps.get("workload_output") == ("incomplete" if logs_exit else None)
    assert (b"output was not captured: problem" in result.stderr) is bool(logs_exit)
    assert result.stdout == b"hello\n"


@pytest.mark.parametrize("runner_name", ["pbs", "lsf"])
def test_relative_capsule_dir_survives_a_change_of_directory(tmp_path, monkeypatch, runner_name):
    monkeypatch.setattr(_poll, "jittered_sleep", lambda _interval: None)
    monkeypatch.chdir(tmp_path)
    script = tmp_path / "script"
    if runner_name == "pbs":
        runner = PBSRunner(
            qsub_bin=_stub(tmp_path, "qsub", f"cat > {script}; echo 9.h\n"),
            qstat_bin=_stub(tmp_path, "qstat", "printf 'job_state = C\\nexit_status = 0\\n'\n"),
        )
    else:
        runner = LSFRunner(
            bsub_bin=_stub(tmp_path, "bsub", f"cat > {script}; echo 'Job <9>'\n"),
            bjobs_bin=_stub(tmp_path, "bjobs", "echo '9 u DONE q h h n t'\n"),
        )
    Path("capsule").mkdir()
    result = runner.run(RunnerJobSpec(
        run_id=RUN_ID, command=["sh", "-c", 'cd / && test -d "$NOVAFABRIC_CAPSULE_DIR"'],
        capsule_dir=Path("capsule"), env={}, runner_options={}, timeout_s=30,
    ))

    # No scheduler wrote the logs, so the capture says the output is missing.
    assert result.runner_metadata["output_capture"] == "incomplete"
    done = subprocess.run(
        ["bash", str(script)],
        env={"PATH": "/usr/bin:/bin", "PBS_O_WORKDIR": str(tmp_path)},
    )
    assert done.returncode == 0


@pytest.mark.parametrize("script_ran", [False, True])
def test_lsf_records_an_error_log_that_never_appears(tmp_path, monkeypatch, script_ran):
    # The job script leaves the `-e` file, so only a job whose file is gone lost it.
    monkeypatch.setattr(_poll, "jittered_sleep", lambda _interval: None)
    capsule = tmp_path / "capsule"
    run = "cat > job.sh; LSB_JOBID=20 bash job.sh >/dev/null; " if script_ran else "cat >/dev/null; "
    runner = LSFRunner(
        bsub_bin=_stub(tmp_path, "bsub", (
            f"cd {tmp_path}; {run}: > {capsule}/stdout.20.log\n"
            "echo 'Job <20> is submitted to queue <normal>.'\n"
        )),
        bjobs_bin=_stub(tmp_path, "bjobs", (
            'case "$*" in *exit_code*) echo 0;; *) echo "20 user1 DONE normal";; esac\n'
        )),
        bkill_bin=_stub(tmp_path, "bkill", "exit 0\n"),
    )
    result = runner.run(_spec(capsule, poll_interval_s=0.01))

    assert result.exit_code == 0
    assert result.runner_metadata.get("incomplete_streams") == (
        None if script_ran else ["stderr"]
    )
    assert (b"job log not found" in result.stderr) is not script_ran


@pytest.mark.parametrize(
    ("reason", "started"), [("TERM_PRE_EXEC_FAIL", False), ("TERM_MEMLIMIT", True)]
)
def test_lsf_expects_no_error_log_of_a_job_it_never_started(tmp_path, monkeypatch, reason, started):
    monkeypatch.setattr(_poll, "jittered_sleep", lambda _interval: None)
    capsule = tmp_path / "capsule"
    runner = LSFRunner(
        bsub_bin=_stub(tmp_path, "bsub", (
            f"cat >/dev/null; : > {capsule}/stdout.21.log\n"
            "echo 'Job <21> is submitted to queue <normal>.'\n"
        )),
        bjobs_bin=_stub(tmp_path, "bjobs", (
            f'case "$*" in *exit_code*) echo 1;; *exit_reason*) echo {reason};; '
            '*) echo "21 user1 EXIT normal";; esac\n'
        )),
        bkill_bin=_stub(tmp_path, "bkill", "exit 0\n"),
    )
    result = runner.run(_spec(capsule, poll_interval_s=0.01))

    assert result.runner_metadata.get("incomplete_streams") == (["stderr"] if started else None)
    assert (b"job log not found" in result.stderr) is started
