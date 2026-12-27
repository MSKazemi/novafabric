"""Maskers and ``--pii-subject`` read every file a capsule keeps.

A Slurm, PBS or LSF capture keeps the scheduler's raw log files (and PBS the job
script) in the capsule beside ``outputs/stdout.txt``. The masking steps walked only a
fixed list of files, so a value only a masker knows stayed in clear text in them.

The schedulers here are small shell scripts that write the log files a job would.
"""

from __future__ import annotations

import json
import signal
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture import secrets
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.finalize import evidence_digests
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.capture.recover import recover_capsules
from novafabric.masking import MaskerSpec, MaskingPipeline
from novafabric.masking._registry import LoadedMasker
from novafabric.masking.examples import EmailMasker
from novafabric.pii.capture_stage import SubjectEnvelopeStage
from novafabric.pii.dek.store import DEKStore
from novafabric.pii.envelope import subjects_opened
from novafabric.runners import _local
from novafabric.runners._lsf import LSFRunner
from novafabric.runners._pbs import PBSRunner
from novafabric.runners._slurm import SlurmRunner

pytestmark = pytest.mark.skipif(
    not hasattr(signal, "SIGKILL"), reason="the fake schedulers are POSIX shell scripts"
)

EMAIL = "alice.smith@example.com"
TOKEN = "ghp" + "_" + "Ab3dEf6hIj" * 3 + "Kl3mNp"
RUNNERS = ("slurm", "pbs", "lsf")

#: A job's output: each script below writes this to its stdout log.
ONE_LINE = f"printf 'mail {EMAIL}\\n' > \"$o\""


def _script(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return str(path)


def _runner(bins: Path, name: str, job: str) -> tuple[Any, dict[str, Any]]:
    """A runner over fake commands whose job runs *job* (``$o``/``$e``: its log files)."""
    bins.mkdir(exist_ok=True)
    quiet = _script(bins / "quiet", "exit 0")
    options: dict[str, Any] = {"poll_interval_s": 0.05}
    error = f"printf 'err mail {EMAIL}\\n' > \"$e\""
    if name == "slurm":
        sbatch = _script(bins / "sbatch", f"""
for a in "$@"; do case $a in --output=*) o=${{a#--output=}};; --error=*) e=${{a#--error=}};; esac; done
cat >/dev/null
o=$(printf '%s' "$o" | sed 's/%j/4711/'); e=$(printf '%s' "$e" | sed 's/%j/4711/')
d=$(dirname "$o")
{job}
{error}
echo 4711""")
        scontrol = _script(bins / "scontrol", 'echo "JobState=COMPLETED ExitCode=0:0"')
        options["partition"] = "debug"
        return SlurmRunner(
            sbatch_bin=sbatch, sacct_bin=quiet, scontrol_bin=scontrol,
            scancel_bin=quiet, squeue_bin=quiet,
        ), options
    directive = "#PBS" if name == "pbs" else "#BSUB"
    job_id = "55.host" if name == "pbs" else "Job <99> is submitted to queue <normal>."
    submit = _script(bins / "submit", f"""
s=$(cat)
o=$(printf '%s\\n' "$s" | sed -n 's/^{directive} -o //p' | sed 's/%J/99/')
e=$(printf '%s\\n' "$s" | sed -n 's/^{directive} -e //p' | sed 's/%J/99/')
d=$(dirname "$o")
{job}
{error}
echo "{job_id}" """)
    if name == "pbs":
        qstat = _script(bins / "qstat", "printf 'job_state = C\\nexit_status = 0\\n'")
        return PBSRunner(qsub_bin=submit, qstat_bin=qstat, qdel_bin=quiet), options
    bjobs = _script(bins / "bjobs", 'echo "99 u DONE normal h h j t"')
    return LSFRunner(bsub_bin=submit, bjobs_bin=bjobs, bkill_bin=quiet), options


def _capture(
    tmp_path: Path, name: str, stage: Any, job: str = ONE_LINE,
    command: tuple[str, ...] = ("echo", EMAIL),
) -> Path:
    runner, options = _runner(tmp_path / "bin", name, job)
    orchestrator = CaptureOrchestrator(
        base_dir=tmp_path / "runs", runner=runner, masking_pipeline=stage
    )
    return orchestrator.run(list(command), runner_options=options).capsule_dir


def _masker() -> MaskingPipeline:
    spec = MaskerSpec(id="novafabric-email", timeout_ms=30_000)
    return MaskingPipeline([LoadedMasker(masker=EmailMasker(), spec=spec)])


def _subject_stage(tmp_path: Path) -> SubjectEnvelopeStage:
    return SubjectEnvelopeStage(
        EMAIL, pepper=b"pepper", dek_store_factory=lambda: DEKStore(tmp_path / "dek.db")
    )


def _holding(capsule: Path, value: str) -> list[str]:
    return sorted(
        path.relative_to(capsule).as_posix()
        for path in capsule.rglob("*")
        if path.is_file() and value.encode() in path.read_bytes()
    )


def _stdout_log(capsule: Path, name: str) -> Path:
    pattern = {"slurm": "slurm-4711.out", "pbs": "stdout.*.log", "lsf": "stdout.99.log"}
    (log,) = capsule.glob(pattern[name])
    return log


def _proof(capsule: Path) -> dict[str, Any]:
    proof: dict[str, Any] = json.loads((capsule / "redaction-proof.json").read_text())
    return proof


def _assert_digests_bind(capsule: Path) -> None:
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["evidence_digests"] == evidence_digests(capsule)


@pytest.mark.parametrize("step", ["masker", "pii-subject"])
@pytest.mark.parametrize("name", RUNNERS)
def test_no_file_of_a_scheduled_capture_keeps_the_value(
    tmp_path: Path, name: str, step: str
) -> None:
    stage = _masker() if step == "masker" else _subject_stage(tmp_path)

    capsule = _capture(tmp_path, name, stage)

    assert _holding(capsule, EMAIL) == []
    assert _stdout_log(capsule, name).read_text().startswith("mail ")  # kept, not removed
    if name == "pbs":
        assert list(capsule.glob("nova-*.pbs"))  # the kept job script was read too
    _assert_digests_bind(capsule)


class _FailingStep:
    """A masking step that raises, as a defect in the pipeline would."""

    def run(self, capsule_dir: Path, run_id: str, targets: Any = None) -> Any:
        raise RuntimeError("masking failed")

    def mask_mapping(self, obj: Any, ref: str, kind: str, run_id: str) -> Any:
        return {**obj, "command": ["withheld"]}, [], []


@pytest.mark.parametrize("name", RUNNERS)
def test_a_failed_masking_step_withholds_the_scheduler_files(tmp_path: Path, name: str) -> None:
    capsule = _capture(tmp_path, name, _FailingStep())

    assert _holding(capsule, EMAIL) == []
    log = _stdout_log(capsule, name)
    assert log.read_text() == f"[novafabric: {log.name} withheld — masking failed]\n"
    dropped = {e["target_ref"] for e in _proof(capsule)["masker_errors"]}
    assert log.name in dropped
    assert "sitecustomize.py" not in dropped  # NovaFabric's own loader holds no run data
    _assert_digests_bind(capsule)


def test_builtin_rules_read_a_log_before_the_maskers_do(tmp_path: Path) -> None:
    job = f"printf 'key {TOKEN}\\nmail {EMAIL}\\n' > \"$o\""

    capsule = _capture(tmp_path, "pbs", _masker(), job)

    assert _holding(capsule, TOKEN) == [] and _holding(capsule, EMAIL) == []
    log = _stdout_log(capsule, "pbs")
    assert "[REDACTED:github-token]" in log.read_text()
    assert _proof(capsule)["residual_check"]["residual_findings"] == 0


@pytest.mark.parametrize("step", ["masker", "pii-subject"])
def test_output_past_the_capture_cap_is_kept_and_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 300)
    monkeypatch.setattr(_local, "OUTPUT_CAP_BYTES", 500)
    job = (
        'i=0; : > "$o"; while [ $i -lt 40 ]; do '
        f"printf 'line-%03d {EMAIL}\\n' $i >> \"$o\"; i=$((i+1)); done\n"
        "printf 'crlf\\r\\nno-line-end' >> \"$o\""
    )
    stage = _masker() if step == "masker" else _subject_stage(tmp_path)

    capsule = _capture(tmp_path, "slurm", stage, job, command=("true",))

    assert _holding(capsule, EMAIL) == []
    log = _stdout_log(capsule, "slurm").read_bytes()
    assert all(f"line-{i:03d} ".encode() in log for i in range(40))
    assert b"crlf\r\n" in log and log.endswith(b"no-line-end")
    assert b"not kept" in (capsule / "outputs" / "stdout.txt").read_bytes()
    _assert_digests_bind(capsule)


def test_only_the_line_too_long_to_mask_is_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 100)
    job = (
        "{ printf 'before\\n'; head -c 300 /dev/zero | tr '\\0' x; "
        f"printf ' {EMAIL}\\nafter {EMAIL}\\n'; }} > \"$o\""
    )

    capsule = _capture(tmp_path, "pbs", _masker(), job, command=("true",))

    lines = _stdout_log(capsule, "pbs").read_text().splitlines()
    assert lines == [
        "before", "[novafabric: line withheld — too long to mask]", "after [MASKED:email]",
    ]
    errors = [e for e in _proof(capsule)["masker_errors"] if ".log#" in e["target_ref"]]
    assert [(e["target_ref"].split("#")[1], e["reason"], e["action_taken"]) for e in errors] == [
        ("L2", "oversize", "drop")
    ]


def test_files_the_workload_wrote_into_the_capsule_are_masked(tmp_path: Path) -> None:
    job = f"""printf 'ok\\n' > "$o"
mkdir "$d/sub"
printf 'to: {EMAIL}\\n' > "$d/sub/notes.yaml"
printf '{{"to": "{EMAIL}"}}\\n' > "$d/mine.jsonl"
printf '# {EMAIL}\\n' > "$d/sitecustomize.py"
chmod 600 "$d/sub/notes.yaml" """

    capsule = _capture(tmp_path, "pbs", _masker(), job)

    assert _holding(capsule, EMAIL) == []
    assert (capsule / "sub" / "notes.yaml").read_text() == "to: [MASKED:email]\n"
    assert (capsule / "sub" / "notes.yaml").stat().st_mode & 0o777 == 0o600


def test_erasure_finds_a_subject_whose_only_token_is_in_a_log(tmp_path: Path) -> None:
    capsule = _capture(
        tmp_path, "pbs", _subject_stage(tmp_path), command=("true",)
    )
    (capsule / "outputs" / "stdout.txt").unlink()
    (capsule / "outputs" / "stderr.txt").unlink()
    store = DEKStore(tmp_path / "dek.db")
    try:
        key = store.get_or_create_dek(EMAIL)
        assert subjects_opened(capsule, [key], due={EMAIL}) == {EMAIL}
    finally:
        store.close()


def test_recovery_of_a_masked_run_withholds_a_scheduler_log(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    writer = CapsuleWriter("01KILLEDRUN00000000000000", runs, masked=True)
    writer.open()
    (writer.capsule_dir / "slurm-4711.out").write_text(f"mail {EMAIL}\n")
    writer.release_lock(keep_file=True)

    (outcome,) = recover_capsules(runs)

    assert outcome.withheld
    assert _holding(writer.capsule_dir, EMAIL) == []
