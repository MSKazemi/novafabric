"""A job that never entered the submit directory, an exit status of 125, and job logs
that are not regular files.

The schedulers and ``docker`` are stub commands; no cluster or daemon is contacted.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from novafabric.runners import _docker as _docker_runner
from novafabric.runners import _poll
from novafabric.runners._docker import DockerRunner
from novafabric.runners._lsf import LSFRunner
from novafabric.runners._pbs import PBSRunner
from novafabric.runners._slurm import SlurmRunner
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec, interrupted_result

RUN_ID = "01ABCDEFGHJKMNPQRSTVWXYZ12"
Stub = Callable[[str, str], str]


@pytest.fixture
def stub(tmp_path: Path) -> Stub:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    def write(name: str, text: str) -> str:
        path = bin_dir / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    return write


def _spec(tmp_path: Path, command: list[str], **options: object) -> RunnerJobSpec:
    capsule = tmp_path / "capsule"
    capsule.mkdir(exist_ok=True)
    return RunnerJobSpec(
        run_id=RUN_ID, capsule_dir=capsule, command=command, env={}, timeout_s=20,
        runner_options={"poll_interval_s": 0.01, **options},
    )


# --- the submit directory ---------------------------------------------------


def _run_without_submit_dir(
    runner_name: str, stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    command: list[str], *, remove: bool = True,
) -> tuple[RunnerJobResult, Path]:
    """Run *command* on a "node" that starts the job in ``/``, with the submit
    directory removed first when *remove* (as on a node that does not mount it)."""
    submit = tmp_path / "submit"
    submit.mkdir()
    monkeypatch.chdir(submit)
    rc = tmp_path / "rc"
    lose = f"rmdir {submit}; " if remove else ""
    directives = (
        "script=$(cat)\n"
        "out=$(sed -n 's/^#{p} -o //p' <<<\"$script\")\n"
        "err=$(sed -n 's/^#{p} -e //p' <<<\"$script\")\n"
    )
    options: dict[str, object] = {}
    runner: PBSRunner | SlurmRunner
    if runner_name == "pbs":
        runner = PBSRunner(
            qsub_bin=stub("qsub", "#!/bin/bash\n" + directives.format(p="PBS") + (
                f"{lose}cd /; PBS_O_WORKDIR={submit} bash <<<\"$script\" >\"$out\" 2>\"$err\"\n"
                f"echo $? > {rc}; echo 77.head\n"
            )),
            qstat_bin=stub("qstat", (
                f"#!/bin/sh\nprintf 'job_state = C\\nexit_status = %s\\n' \"$(cat {rc})\"\n"
            )),
        )
    else:
        options["partition"] = "p"
        runner = SlurmRunner(
            sbatch_bin=stub("sbatch", (
                "#!/bin/bash\nscript=$(cat)\n"
                "for a in \"$@\"; do case $a in --output=*) out=${a#*=};; "
                "--error=*) err=${a#*=};; esac; done\n"
                f"{lose}cd /; sh <<<\"$script\" >\"${{out//%j/5}}\" 2>\"${{err//%j/5}}\"\n"
                f"echo $? > {rc}; echo 5\n"
            )),
            scontrol_bin=stub("scontrol", (
                f"#!/bin/sh\nrc=$(cat {rc})\ns=COMPLETED; [ \"$rc\" = 0 ] || s=FAILED\n"
                "echo \"JobState=$s ExitCode=$rc:0\"\n"
            )),
            sacct_bin=stub("sacct", "#!/bin/sh\nexit 1\n"),
        )
    spec = _spec(tmp_path, command, **options)
    return runner.run(spec), spec.capsule_dir


@pytest.mark.parametrize("runner_name", ["pbs", "slurm"])
def test_a_job_that_cannot_enter_the_submit_directory_does_not_run_the_command(
    runner_name: str, stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = tmp_path / "ran"

    result, capsule = _run_without_submit_dir(
        runner_name, stub, tmp_path, monkeypatch, ["touch", str(ran)]
    )

    assert not ran.exists()
    assert (result.exit_code, result.runner_status) == (127, "failed_setup")
    assert "was not run" in (result.runner_error or "")
    assert b"cannot change to the submit directory" in result.stderr
    assert not (capsule / _poll._NOT_RUN_MARKER).exists()


@pytest.mark.parametrize("runner_name", ["pbs", "slurm"])
def test_a_job_that_finds_the_submit_directory_runs_the_command_in_it(
    runner_name: str, stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _ = _run_without_submit_dir(
        runner_name, stub, tmp_path, monkeypatch, ["sh", "-c", "pwd"], remove=False
    )

    assert (result.exit_code, result.runner_status) == (0, "completed")
    assert result.stdout.startswith(f"{tmp_path / 'submit'}\n".encode())


@pytest.mark.parametrize("runner_name", ["pbs", "slurm"])
def test_a_workload_that_exits_127_is_not_reported_as_not_run(
    runner_name: str, stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _ = _run_without_submit_dir(
        runner_name, stub, tmp_path, monkeypatch, ["sh", "-c", "exit 127"], remove=False
    )

    assert (result.exit_code, result.runner_status) == (127, "completed")


# --- the submit directory, lsf ----------------------------------------------


def _run_lsf(
    stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: list[str], *,
    name: str = "submit", missing: bool = False, cwd: Path | None = None,
    capsule_in_submit: bool = False,
) -> tuple[RunnerJobResult, Path, Path]:
    """Run *command* on a "node" that starts the job as LSF does: in *cwd* when LSF was
    told one, else in the submit directory, else in ``/tmp``. *missing* removes the
    submit directory first. Returns the result, the capsule and the submit directory."""
    submit = tmp_path / name
    submit.mkdir()
    monkeypatch.chdir(submit)
    rc = tmp_path / "rc"
    lose = 'cd /; rmdir "$submit"\n' if missing else ""
    start = f"cd {cwd}" if cwd else 'cd "$submit" 2>/dev/null || cd /tmp'
    runner = LSFRunner(
        bsub_bin=stub("bsub", (
            "#!/bin/bash\nsubmit=$PWD\nscript=$(cat)\n"
            f"printf '%s\\n' \"$script\" > {tmp_path / 'script'}\n"
            "out=$(sed -n 's/^#BSUB -o //p' <<<\"$script\")\n"
            "err=$(sed -n 's/^#BSUB -e //p' <<<\"$script\")\n"
            f"{lose}{start}\n"
            "LS_SUBCWD=$submit bash <<<\"$script\" >\"${out//%J/9}\" 2>\"${err//%J/9}\"\n"
            f"echo $? > {rc}; echo 'Job <9> is submitted'\n"
        )),
        bjobs_bin=stub("bjobs", (
            f"#!/bin/sh\nrc=$(cat {rc})\ncase \"$*\" in\n"
            "*exit_code*) echo $rc ;;\n*exit_reason*) echo - ;;\n"
            "*) s=DONE; [ \"$rc\" = 0 ] || s=EXIT; echo \"9 u $s q h h n t\" ;;\nesac\n"
        )),
    )
    spec = _spec(submit if capsule_in_submit else tmp_path, command)
    return runner.run(spec), spec.capsule_dir, submit


#: A directory name that is not UTF-8, as Python reads it from the filesystem.
NOT_UTF8 = os.fsdecode(b"submit-\xff")


@pytest.mark.parametrize("name", ["submit", NOT_UTF8], ids=["ascii", "not-utf8"])
def test_an_lsf_job_left_in_tmp_without_the_submit_directory_does_not_run_the_command(
    name: str, stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = tmp_path / "ran"

    result, capsule, submit = _run_lsf(
        stub, tmp_path, monkeypatch, ["touch", str(ran)], name=name, missing=True
    )

    assert not ran.exists()
    assert (result.exit_code, result.runner_status) == (127, "failed_setup")
    assert "was not run" in (result.runner_error or "")
    assert b"cannot change to the submit directory " + os.fsencode(submit) in result.stderr
    assert not (capsule / _poll._NOT_RUN_MARKER).exists()


@pytest.mark.parametrize("name", ["submit", NOT_UTF8], ids=["ascii", "not-utf8"])
def test_an_lsf_job_in_the_submit_directory_runs_the_command_there(
    name: str, stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With the capsule inside it, the job script itself holds the directory's name.
    result, _, submit = _run_lsf(
        stub, tmp_path, monkeypatch, ["sh", "-c", "pwd"], name=name, capsule_in_submit=True
    )

    assert (result.exit_code, result.runner_status) == (0, "completed")
    assert result.stdout == os.fsencode(submit) + b"\n"


@pytest.mark.parametrize("missing", [False, True], ids=["submit-there", "submit-missing"])
def test_an_lsf_job_started_in_another_directory_stays_there(
    missing: bool, stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``DEFAULT_JOB_CWD`` and ``bsub -cwd`` choose the directory, not this runner."""
    chosen = tmp_path / "chosen"
    chosen.mkdir()

    result, _, _ = _run_lsf(
        stub, tmp_path, monkeypatch, ["sh", "-c", "pwd"], cwd=chosen, missing=missing
    )

    assert (result.exit_code, result.runner_status) == (0, "completed")
    assert result.stdout == f"{chosen}\n".encode()


def test_an_lsf_workload_that_exits_127_is_not_reported_as_not_run(
    stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _, _ = _run_lsf(stub, tmp_path, monkeypatch, ["sh", "-c", "exit 127"])

    assert (result.exit_code, result.runner_status) == (127, "completed")
    # LSF reads directives only above the first command.
    script = (tmp_path / "script").read_text()
    first = next(ln for ln in script.splitlines() if ln and not ln.startswith("#"))
    assert script.rindex("\n#BSUB ") < script.index(f"\n{first}\n")


# --- docker run exit 125 ----------------------------------------------------

DOCKER_LINE = "docker: Error response from daemon: port is already allocated"
STARTED = "echo '2026-01-01T00:00:00Z container start abc123'"


def _docker(
    stub: Stub, *, events: str, stderr: str, version: str = "Docker version 29.0.0"
) -> DockerRunner:
    return DockerRunner(docker_bin=stub("docker", (
        "#!/bin/sh\ncase $1 in\n"
        f"--version) echo '{version}' ;;\n"
        "image) exit 1 ;;\n"
        f"events) {events} ;;\n"
        f"run) echo out; echo \"{stderr}\" >&2; exit 125 ;;\nesac\n"
    )))


PODMAN = "podman version 5.0.0"
PODMAN_LINE = "Error: initializing source docker://x: manifest unknown"


@pytest.mark.parametrize(
    ("version", "events", "stderr", "status"),
    [
        ("Docker", STARTED, "boom", "completed"),
        # The workload printed docker's words; the daemon's record says it started.
        ("Docker", STARTED, DOCKER_LINE, "completed"),
        ("Docker", ":", DOCKER_LINE, "failed_setup"),
        ("Docker", ":", "See 'docker run --help'.", "failed_setup"),
        # Nothing shows that docker failed.
        ("Docker", "exit 1", "boom", "completed"),
        ("Docker", ":", PODMAN_LINE, "completed"),
        (PODMAN, ":", PODMAN_LINE, "failed_setup"),
        (PODMAN, "exit 125", PODMAN_LINE, "failed_setup"),
        (PODMAN, STARTED, PODMAN_LINE, "completed"),
    ],
    ids=["workload", "workload-prints-docker-line", "docker-not-started", "docker-usage",
         "no-evidence", "error-line-under-docker", "podman-not-started",
         "podman-no-events", "podman-workload"],
)
def test_exit_125_is_a_setup_failure_only_with_evidence(
    stub: Stub, tmp_path: Path, version: str, events: str, stderr: str, status: str
) -> None:
    runner = _docker(stub, events=events, stderr=stderr, version=version)

    result = runner.run(_spec(tmp_path, ["x"], image="i"))

    assert (result.exit_code, result.runner_status) == (125, status)
    assert (result.runner_error is None) == (status == "completed")


def test_a_client_that_cannot_write_host_files_still_runs_the_workload_once(
    stub: Stub, tmp_path: Path
) -> None:
    """A confined ``docker`` does not see the host's ``/tmp``: it must not be asked to."""
    runs = tmp_path / "runs"
    runner = DockerRunner(docker_bin=stub("docker", (
        "#!/bin/sh\n[ \"$1\" = run ] || exit 0\n"
        f"echo run >> {runs}\n"
        "for a in \"$@\"; do [ \"$a\" = --cidfile ] && "
        "{ echo 'failed to create the container ID file' >&2; exit 127; }; done\n"
        "echo ran\n"
    )))

    result = runner.run(_spec(tmp_path, ["x"], image="i"))

    assert (result.exit_code, result.runner_status, result.stdout) == (0, "completed", b"ran\n")
    assert runs.read_text() == "run\n"


@pytest.mark.parametrize("stop", [KeyboardInterrupt(), SystemExit(143)], ids=["int", "term"])
def test_an_interrupt_after_the_workload_keeps_its_output(
    stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: BaseException
) -> None:
    def interrupted(*_args: object) -> bool:
        raise stop

    runner = _docker(stub, events=":", stderr="boom")
    monkeypatch.setattr(runner, "_daemon_recorded_start", interrupted)

    with pytest.raises(type(stop)):
        runner.run(_spec(tmp_path, ["x"], image="i"))

    result = interrupted_result(stop)
    assert result is not None
    assert (result.stdout, result.stderr) == (b"out\n", b"boom\n")
    assert "after the workload had exited with status 125" in (result.runner_error or "")


# --- job logs ---------------------------------------------------------------


def _plant(kind: str, path: Path, elsewhere: Path) -> None:
    if kind == "fifo":
        os.mkfifo(path)
    elif kind == "symlink":
        path.symlink_to(elsewhere)
    elif kind == "dangling":
        path.symlink_to(path.with_name("nothing"))
    else:
        path.mkdir()


@pytest.mark.timeout(60)  # a FIFO that is waited on would hang
@pytest.mark.parametrize("kind", ["fifo", "symlink", "dangling", "directory"])
def test_a_log_that_is_not_a_regular_file_is_not_read(kind: str, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("not job output\n")
    out, err = tmp_path / "out.log", tmp_path / "err.log"
    _plant(kind, out, elsewhere)
    err.write_text("kept\n")
    metadata: dict[str, object] = {}

    stdout, stderr = _poll.read_finished_logs(out, err, poll_interval=0, metadata=metadata)

    assert stdout == b""
    assert stderr.startswith(b"kept\n")
    assert f"job log not read, output not captured: {out}".encode() in stderr
    assert b"not job output" not in stderr
    assert b"job log not found" not in stderr
    assert metadata == {"output_capture": "incomplete", "incomplete_streams": ["stdout"]}


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file without read permission")
def test_a_log_without_read_permission_is_incomplete_not_a_crash(tmp_path: Path) -> None:
    out, err = tmp_path / "out.log", tmp_path / "err.log"
    out.write_text("hidden\n")
    out.chmod(0)
    err.write_text("")
    metadata: dict[str, object] = {}

    stdout, _ = _poll.read_log_pair(out, err, metadata=metadata)

    assert stdout == b""
    assert metadata["incomplete_streams"] == ["stdout"]


def test_logs_in_a_linked_output_directory_are_read(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "out.log").write_text("out\n")
    (real / "err.log").write_text("err\n")
    linked = tmp_path / "linked"
    linked.symlink_to(real)
    metadata: dict[str, object] = {}

    pair = _poll.read_finished_logs(
        linked / "out.log", linked / "err.log", poll_interval=0, metadata=metadata
    )

    assert pair == (b"out\n", b"err\n")
    assert metadata == {}


@pytest.mark.parametrize("reason", ["TERM_CWD_NOTEXIST", "TERM_PRE_EXEC_FAIL: pre-exec failed"])
def test_an_lsf_job_that_lsf_never_started_is_reported_as_not_run(
    reason: str, stub: Stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``LSB_EXIT_IF_CWD_NOTEXIST=Y``: LSF ends the job itself, so no script line runs."""
    monkeypatch.chdir(tmp_path)
    runner = LSFRunner(
        bsub_bin=stub("bsub", "#!/bin/sh\ncat >/dev/null\necho 'Job <9> is submitted'\n"),
        bjobs_bin=stub("bjobs", (
            "#!/bin/sh\ncase \"$*\" in\n"
            "*exit_code*) echo 1 ;;\n"
            f"*exit_reason*) echo '{reason}' ;;\n"
            "*) echo '9 u EXIT q h h n t' ;;\nesac\n"
        )),
    )

    result = runner.run(_spec(tmp_path, ["true"]))

    assert (result.exit_code, result.runner_status) == (127, "failed_setup")
    assert "was not run" in (result.runner_error or "")
    assert reason in (result.runner_error or "")


def test_a_termination_after_the_docker_client_exited_is_deferred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the default action, a SIGTERM there lost the output and left no capsule.yaml."""
    deferred: list[bool] = []
    monkeypatch.setattr(
        "novafabric.capture._finalise_guard.defer_signals", lambda: deferred.append(True)
    )

    _docker_runner._run_bounded(
        [sys.executable, "-c", "pass"], timeout=20, env=dict(os.environ)
    )
    assert deferred == [True]

    with pytest.raises(subprocess.TimeoutExpired):
        _docker_runner._run_bounded(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=0.2, env=dict(os.environ),
        )
    assert deferred == [True]  # a deadline is not the client's own end


def test_logs_a_cancelled_job_never_delivered_are_lost_output(tmp_path: Path) -> None:
    out, err = tmp_path / "out.log", tmp_path / "err.log"
    metadata: dict[str, object] = {}

    _, stderr = _poll.read_log_pair(out, err, metadata=metadata, lost_if_absent=(out, err))

    assert metadata == {
        "output_capture": "incomplete", "incomplete_streams": ["stdout", "stderr"],
    }
    assert b"job log not found" in stderr

