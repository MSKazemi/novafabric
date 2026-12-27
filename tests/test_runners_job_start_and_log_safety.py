"""A job that never entered the submit directory, an exit status of 125, and job logs
that are not regular files.

The schedulers and ``docker`` are stub commands; no cluster or daemon is contacted.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from novafabric.runners import _poll
from novafabric.runners._docker import DockerRunner
from novafabric.runners._lsf import LSFRunner
from novafabric.runners._pbs import PBSRunner
from novafabric.runners._slurm import SlurmRunner
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec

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
    runner: PBSRunner | LSFRunner | SlurmRunner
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
    elif runner_name == "lsf":
        runner = LSFRunner(
            bsub_bin=stub("bsub", "#!/bin/bash\n" + directives.format(p="BSUB") + (
                f"{lose}cd /; LS_SUBCWD={submit} bash <<<\"$script\" "
                ">\"${out//%J/9}\" 2>\"${err//%J/9}\"\n"
                f"echo $? > {rc}; echo 'Job <9> is submitted'\n"
            )),
            bjobs_bin=stub("bjobs", (
                f"#!/bin/sh\nrc=$(cat {rc})\ncase \"$*\" in\n"
                "*exit_code*) echo $rc ;;\n*exit_reason*) echo - ;;\n"
                "*) s=DONE; [ \"$rc\" = 0 ] || s=EXIT; echo \"9 u $s q h h n t\" ;;\nesac\n"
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


@pytest.mark.parametrize("runner_name", ["pbs", "lsf", "slurm"])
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


@pytest.mark.parametrize("runner_name", ["pbs", "lsf", "slurm"])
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


# --- docker run exit 125 ----------------------------------------------------

DOCKER_LINE = "docker: Error response from daemon: port is already allocated"
STARTED = "echo '2026-01-01T00:00:00Z container start abc123'"


def _docker(stub: Stub, *, created: bool, events: str, stderr: str) -> DockerRunner:
    cidfile = 'c=""; p=""; for a in "$@"; do [ "$p" = --cidfile ] && c=$a; p=$a; done\n'
    write = "echo abc123 > \"$c\"\n" if created else ""
    return DockerRunner(docker_bin=stub("docker", (
        "#!/bin/sh\ncase $1 in\nimage) exit 1 ;;\n"
        f"events) {events} ;;\n"
        f"run) {cidfile}{write}echo '{stderr}' >&2; exit 125 ;;\nesac\n"
    )))


@pytest.mark.parametrize(
    ("created", "events", "stderr", "status", "evidence"),
    [
        (True, STARTED, "boom", "completed", None),
        # The workload printed docker's words; the daemon's record says it started.
        (True, STARTED, DOCKER_LINE, "completed", None),
        (False, ":", DOCKER_LINE, "failed_setup", "no container was created"),
        (True, ":", DOCKER_LINE, "failed_setup", "shows no start"),
        # Nothing shows that docker failed.
        (True, "exit 1", "boom", "completed", None),
    ],
    ids=["workload", "workload-prints-docker-line", "no-container", "not-started",
         "no-evidence"],
)
def test_exit_125_is_a_setup_failure_only_with_evidence(
    stub: Stub, tmp_path: Path, created: bool, events: str, stderr: str, status: str,
    evidence: str | None,
) -> None:
    runner = _docker(stub, created=created, events=events, stderr=stderr)

    result = runner.run(_spec(tmp_path, ["x"], image="i"))

    assert (result.exit_code, result.runner_status) == (125, status)
    if evidence is None:
        assert result.runner_error is None
    else:
        assert evidence in (result.runner_error or "")


def test_the_cidfile_is_outside_the_capsule_and_removed(stub: Stub, tmp_path: Path) -> None:
    seen = tmp_path / "cidfile-path"
    runner = DockerRunner(docker_bin=stub("docker", (
        "#!/bin/sh\n[ \"$1\" = run ] || exit 0\n"
        f"p=\"\"; for a in \"$@\"; do [ \"$p\" = --cidfile ] && echo \"$a\" > {seen}; p=$a; done\n"
    )))
    spec = _spec(tmp_path, ["x"], image="i")

    runner.run(spec)

    cidfile = Path(seen.read_text().strip())
    assert spec.capsule_dir not in cidfile.parents
    assert not cidfile.parent.exists()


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
