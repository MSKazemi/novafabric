"""Batch runners against what OpenPBS, LSF and Slurm really do with a job.

The schedulers are stub commands on a private ``PATH``; no cluster is contacted.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.runners import _poll
from novafabric.runners._lsf import LSFRunner
from novafabric.runners._pbs import PBSRunner
from novafabric.runners._slurm import SlurmRunner
from novafabric.runners._types import RunnerJobSpec

RUN_ID = "01ABCDEFGHJKMNPQRSTVWXYZ12"

# OpenPBS qsub: a ``-v`` name without a value must be set in qsub's environment
# (set_job_env in https://github.com/openpbs/openpbs/blob/master/src/cmds/qsub.c).
QSUB = """#!/bin/bash
script=$(cat)
for name in $(sed -n 's/^#PBS -v //p' <<<"$script" | tr , ' '); do
  if [ -z "${!name+x}" ]; then
    echo 'qsub: cannot send environment with the job' >&2; exit 1
  fi
done
out=$(sed -n 's/^#PBS -o //p' <<<"$script"); err=$(sed -n 's/^#PBS -e //p' <<<"$script")
PBS_O_WORKDIR=$PWD bash <<<"$script" >"$out" 2>"$err"
echo 77.head
"""

# The job report LSF adds to the ``-o`` file quotes the submitted script.
BSUB = """#!/bin/bash
script=$(cat)
out=$(sed -n 's/^#BSUB -o //p' <<<"$script"); out=${out//%J/42}
bash <<<"$script" >"$out" 2>/dev/null
printf '\\nYour job looked like:\\n\\n----\\n# LSBATCH: User input\\n%s\\n\\n----\\n\\n' \\
  "$script" >>"$out"
echo 'The output (if any) is above this job summary.' >>"$out"
echo 'Job <42> is submitted to queue <normal>.'
"""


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


def _spec(tmp_path: Path, command: list[str], **options: object) -> RunnerJobSpec:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    return RunnerJobSpec(
        run_id=RUN_ID, capsule_dir=capsule, command=command, env={}, timeout_s=5,
        runner_options={"poll_interval_s": 0.01, **options},
    )


def _forgetful_pbs(stub) -> None:
    """A server without ``job_history_enable``: a finished job is an unknown one."""
    stub("qsub", QSUB)
    for tool in ("qstat", "qdel"):
        stub(tool, f"#!/bin/sh\necho '{tool}: Unknown Job Id 77.head' >&2\nexit 153\n")


@pytest.mark.parametrize("code", [0, 3])
def test_a_finished_pbs_job_the_server_forgot_keeps_its_exit_code(
    stub, tmp_path: Path, code: int
) -> None:
    _forgetful_pbs(stub)
    spec = _spec(tmp_path, ["sh", "-c", f"echo hi; exit {code}"])

    result = PBSRunner().run(spec)

    assert (result.exit_code, result.runner_status) == (code, "completed")
    assert result.stdout == b"hi\n"
    assert not list(spec.capsule_dir.glob(".nova-exit*"))


def test_a_forgotten_pbs_job_that_recorded_no_exit_status_is_unknown(
    stub, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _forgetful_pbs(stub)
    # The job's shell is killed with the workload, as at a walltime limit.
    with caplog.at_level("WARNING"):
        result = PBSRunner().run(_spec(tmp_path, ["sh", "-c", "kill -9 $PPID"]))

    assert (result.exit_code, result.runner_status) == (1, "unknown")
    assert "its outcome is unknown" in (result.runner_error or "")
    assert "its outcome is unknown" in caplog.text


def test_a_successful_pbs_job_whose_exit_status_is_not_visible_is_not_killed(
    stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forgetful_pbs(stub)
    # The job wrote 0, but the submit host does not see the file while it waits.
    stub("qsub", QSUB.replace(
        "echo 77.head", f'mv {tmp_path}/caps/*/.nova-exit.* {tmp_path}/hidden; echo 77.head'
    ))
    monkeypatch.chdir(tmp_path)

    result = CaptureOrchestrator(base_dir=tmp_path / "caps", runner=PBSRunner()).run(
        command=["true"], runner_options={"poll_interval_s": 0.01}
    )

    assert (tmp_path / "hidden").read_text() == "0\n"
    assert result.runner_status == "unknown"
    manifest = yaml.safe_load((result.capsule_dir / "capsule.yaml").read_text())
    assert manifest["status"] == "aborted"
    assert manifest["error"]["type"] == "OutcomeUnknown"


def test_a_pbs_job_listed_as_finished_without_an_exit_status_is_still_killed(
    stub, tmp_path: Path
) -> None:
    stub("qsub", QSUB)
    stub("qstat", "#!/bin/sh\necho '    job_state = F'\n")

    result = PBSRunner().run(_spec(tmp_path, ["true"]))

    assert (result.exit_code, result.runner_status) == (1, "killed")


def test_an_unreachable_pbs_server_does_not_end_the_wait(stub, tmp_path: Path) -> None:
    stub("qstat", "#!/bin/sh\necho 'qstat: cannot connect to server head' >&2\nexit 111\n")

    assert PBSRunner()._query_state("77.head") == (None, "")


def test_pbs_forwards_pythonpath_only_when_it_is_set(
    stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forgetful_pbs(stub)
    monkeypatch.setenv("PYTHONPATH", "/app/src")
    spec = _spec(tmp_path, ["sh", "-c", 'echo "$PYTHONPATH"'])

    assert PBSRunner().run(spec).stdout == f"{spec.capsule_dir}:/app/src\n".encode()
    kept = next(spec.capsule_dir.glob("nova-*.pbs")).read_text()
    assert "#PBS -v PYTHONPATH\n" in kept


def test_the_lsf_job_report_does_not_put_secrets_in_the_capsule(stub, tmp_path: Path) -> None:
    stub("bsub", BSUB)
    stub("bjobs", "#!/bin/sh\necho '42 me DONE normal h n x Dec 24 10:00'\n")
    value, password = "it's-" + "s3cr3t", "hunter2" + "-pw"
    spec = _spec(
        tmp_path, ["sh", "-c", "echo ran", "job", "--password", password],
        extra_env={"SETTING": value},
    )

    result = LSFRunner().run(spec)

    on_disk = (spec.capsule_dir / "stdout.42.log").read_bytes()
    for text in (result.stdout, on_disk):
        assert text.startswith(b"ran\n")
        assert b"export SETTING=***" in text
        assert b"s3cr3t" not in text
        assert password.encode() not in text
    assert "job_report_unmasked" not in result.runner_metadata


def test_masking_the_lsf_report_does_not_follow_a_link(stub, tmp_path: Path) -> None:
    from novafabric.runners._lsf import _mask_job_report

    target = tmp_path / "other"
    text = b"# LSBATCH: User input\nexport K=value\nThe output (if any)"
    target.write_bytes(text)
    (tmp_path / "log").symlink_to(target)

    metadata: dict[str, object] = {}
    _mask_job_report(tmp_path / "log", [(b"export K=value", b"export K=*****")], 0.01, metadata)

    assert target.read_bytes() == text
    assert metadata == {"job_report_unmasked": True}


@pytest.mark.parametrize("case", ["late report", "cut report", "read-only log"])
def test_an_lsf_report_that_was_not_masked_is_said(
    stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    bsub = BSUB
    if case == "late report":
        bsub = bsub.replace("printf ", "false && printf ").replace("echo 'The output", "# '")
    elif case == "cut report":
        bsub = bsub.replace("echo 'The output", "# '")
    else:
        real = os.open

        def refuse(path, flags, *args, **kwargs):
            if str(path).endswith("stdout.42.log") and flags & os.O_RDWR:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", refuse)
    stub("bsub", bsub)
    stub("bjobs", "#!/bin/sh\necho '42 me DONE normal h n x Dec 24 10:00'\n")
    value = "it's-" + "s3cr3t"

    with caplog.at_level("WARNING"):
        result = LSFRunner().run(_spec(tmp_path, ["true"], extra_env={"SETTING": value}))

    assert result.runner_metadata["job_report_unmasked"] is True
    assert "stdout.42.log was not masked" in caplog.text
    assert "s3cr3t" not in caplog.text
    assert b"s3cr3t" not in result.stdout


def test_no_batch_job_may_be_requeued_into_the_same_capsule(
    stub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SBATCH_REQUEUE", "1")  # an option on the command line wins
    seen: list[tuple[list[str], str]] = []
    real = subprocess.run

    def record(argv, **kwargs):
        if os.path.basename(argv[0]) in ("sbatch", "qsub", "bsub"):
            seen.append((argv, kwargs["input"].decode()))
            return subprocess.CompletedProcess(argv, 1, b"", b"refused")
        return real(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    spec = _spec(tmp_path, ["true"], partition="p")
    for runner in (SlurmRunner(), PBSRunner(), LSFRunner()):
        runner.run(spec)

    (sbatch, _), (_, pbs), (_, lsf) = seen
    assert "--no-requeue" in sbatch
    assert "#PBS -r n\n" in pbs
    assert "#BSUB -rn\n" in lsf
