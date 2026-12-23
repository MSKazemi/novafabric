"""Maskers, ``--pii-subject`` and a capture that did not finish (ADR-0135, ADR-0314).

The finalise guard and ``nova doctor --recover`` run no masker. Where maskers or
``--pii-subject`` apply, no file is kept on the built-in rules alone: every file they
read is withheld.

Failures are injected inside real ``nova`` processes.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from novafabric.capture import _run_lock, finalize, recover
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.masking._project import project_maskers_configured
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals and flock")

# Only a masker knows this value: no built-in rule redacts an address.
EMAIL = "alice.smith@example.com"
MASKER = "novafabric.masking.examples:EmailMasker"
CONFIG = f"masking:\n  enabled: true\n  maskers:\n    - id: {MASKER}\n"
NOVA = [sys.executable, "-m", "novafabric.cli.main"]
TIMEOUT_S = 120
#: The schema in force, which an installed CLI validates against (ADR-0223).
_PROOF_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "src" / "novafabric" / "schemas" / "secret-redaction.schema.json"
)
#: ``--pii-subject`` refuses to start without one.
_ENV = {"NOVA_PII_PEPPER": "test-" + "pepper"}
_FLAGS = {
    "capture-config": [],
    "experiment": [],
    "capture-flag": ["--masker", MASKER],
    "pii-subject": ["--pii-subject", "user-42"],
    "no-maskers": [],
}

# Records the address in a stream and prints it, without its command holding it.
WORKLOAD = """\
import json, os, sys
email = 'alice' + chr(46) + 'smith' + chr(64) + 'example' + chr(46) + 'com'
with open(os.path.join(os.environ['NOVAFABRIC_CAPSULE_DIR'], 'tool-calls.jsonl'), 'a') as f:
    f.write(json.dumps({'tool_call_id': 't', 'tool_name': 'db', 'arguments': {'to': email}}) + '\\n')
print(email)
sys.exit(7)
"""

# A masker whose code raises what a Ctrl-C raises.
INTERRUPTS = """\
class Interrupts:
    masker_id = 'interrupts'
    masker_version = '1'
    pattern_ids = ('x',)

    def mask(self, field, value, context):
        raise KeyboardInterrupt
"""

# Fails inside a real ``nova`` process, after the workload and before any masker
# (``disk-mid``: while the maskers rewrite the files).
DRIVER = """
import errno, os, signal, sys, time
from novafabric.capture import secrets
from novafabric.masking import _pipeline
mode = sys.argv.pop(1)
real = secrets.SecretScannerV0.scan_and_redact

def full(*args, **kwargs):
    raise OSError(errno.ENOSPC, "No space left on device")

def once(self):
    secrets.SecretScannerV0.scan_and_redact = real
    if mode == "kill":
        os.kill(os.getpid(), signal.SIGKILL)
    if mode == "ctrl-c":
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)
    if mode == "disk-no-room":        # no room for a marker either: the file goes
        _pipeline.replace_capsule_file = full
    full()

if mode == "disk-mid":
    _pipeline.replace_capsule_file = full
elif mode != "none":
    secrets.SecretScannerV0.scan_and_redact = once
from novafabric.cli.main import app
app()
"""


def _project(root: Path, config: str | None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "workload.py").write_text(WORKLOAD)
    (root / "interrupting_masker.py").write_text(INTERRUPTS)
    if config is not None:
        (root / ".novafabric").mkdir(exist_ok=True)
        (root / ".novafabric" / "masking.yaml").write_text(config)
    return root


def _capture(
    tmp_path: Path, mode: str, how: str, flags: list[str] | None = None
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """``nova capture`` or ``nova experiment run`` with *mode* injected; its store."""
    from_config = how in ("capture-config", "experiment")
    project = _project(tmp_path / "project", CONFIG if from_config else None)
    runs = tmp_path / "runs"
    workload = [sys.executable, "workload.py"]
    if how == "experiment":
        (tmp_path / "items.jsonl").write_text(json.dumps({"item_id": "a", "input": "x"}) + "\n")
        args = ["experiment", "run", "--dataset", str(tmp_path / "items.jsonl"),
                "--target", "stub@1.0.0", "--runs-dir", str(runs),
                "--experiments-dir", str(tmp_path / "exp"), "--", *workload]
    else:
        args = ["capture", "--no-daemon", "-o", str(runs),
                *(_FLAGS[how] if flags is None else flags), "--", *workload]
    path = os.pathsep.join(p for p in (str(project), os.environ.get("PYTHONPATH")) if p)
    done = subprocess.run(
        [sys.executable, "-c", DRIVER, mode, *args],
        cwd=project, env={**os.environ, **_ENV, "PYTHONPATH": path},
        capture_output=True, text=True, timeout=TIMEOUT_S,
    )
    return done, runs


def _capsule(runs: Path) -> Path:
    (capsule,) = [p for p in runs.iterdir() if p.is_dir()]
    return capsule


def _holding(root: Path) -> list[str]:
    return sorted(
        p.name for p in root.rglob("*") if p.is_file() and EMAIL.encode() in p.read_bytes()
    )


def _assert_withheld(capsule: Path, *, finished: bool = False) -> None:
    proof = json.loads((capsule / "redaction-proof.json").read_text())
    dropped = {e["target_ref"] for e in proof["masker_errors"] if e["action_taken"] == "drop"}
    assert {"tool-calls.jsonl", "outputs/stdout.txt"} <= dropped
    schema = json.loads(_PROOF_SCHEMA.read_text())
    assert list(Draft202012Validator(schema).iter_errors(proof)) == []
    if not finished:
        assert (capsule / "recovered.json").is_file()
        assert not (capsule / "capsule.yaml").exists()  # still reads as incomplete


@pytest.mark.parametrize("how", ["capture-config", "capture-flag", "pii-subject", "experiment"])
@pytest.mark.parametrize("mode", ["ctrl-c", "disk", "disk-no-room"])
def test_a_capture_that_fails_before_masking_withholds_the_files(
    tmp_path: Path, mode: str, how: str
) -> None:
    done, runs = _capture(tmp_path, mode, how)

    assert _holding(runs) == [], done.stderr
    text = " ".join(done.stderr.split())
    assert "were withheld" in text
    assert "were redacted" not in text
    _assert_withheld(_capsule(runs))
    if how != "experiment" and mode != "ctrl-c":
        assert done.returncode == 7, done.stderr  # the failed workload keeps its status


def test_a_disk_that_fills_while_the_maskers_write_withholds_the_files(tmp_path: Path) -> None:
    done, runs = _capture(tmp_path, "disk-mid", "capture-flag")

    assert _holding(runs) == [], done.stderr
    assert done.returncode == 7, done.stderr
    _assert_withheld(_capsule(runs), finished=True)


def test_a_masker_that_raises_an_interrupt_leaves_no_unmasked_file(tmp_path: Path) -> None:
    done, runs = _capture(
        tmp_path, "none", "no-maskers",
        ["--masker", "interrupting_masker:Interrupts"],
    )

    assert _holding(runs) == [], done.stderr
    assert "were redacted" not in done.stderr


def test_a_finished_capture_leaves_no_record_beside_the_capsule(tmp_path: Path) -> None:
    done, runs = _capture(tmp_path, "none", "capture-flag")

    assert done.returncode == 7, done.stderr
    assert [p.name for p in runs.iterdir() if p.name.endswith(_run_lock.MASKED_SUFFIX)] == []


def _killed(tmp_path: Path, how: str) -> Path:
    done, runs = _capture(tmp_path, "kill", how)
    assert done.returncode == -signal.SIGKILL, done.stderr
    assert _holding(runs)  # raw until recovered, as for any killed run
    return runs


def _doctor(cwd: Path, runs: Path, *flags: str) -> str:
    cwd.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(
        [*NOVA, "doctor", "--recover", "--capsules", str(runs), *flags],
        cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT_S,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return " ".join(done.stdout.split())


@pytest.mark.parametrize("how", ["capture-config", "capture-flag", "pii-subject"])
def test_recovery_of_a_killed_masked_run_withholds_wherever_it_is_run(
    tmp_path: Path, how: str
) -> None:
    runs = _killed(tmp_path, how)

    output = _doctor(tmp_path / "elsewhere", runs)

    assert "file(s) withheld" in output
    assert _holding(runs) == []
    _assert_withheld(_capsule(runs))


def test_recovery_of_a_run_without_maskers_redacts_and_keeps_the_rest(tmp_path: Path) -> None:
    runs = _killed(tmp_path, "no-maskers")

    output = _doctor(tmp_path / "elsewhere", runs)

    assert "withheld" not in output
    assert (_capsule(runs) / "outputs" / "stdout.txt").read_text() == EMAIL + "\n"


def test_recovery_from_another_project_keeps_a_run_that_had_no_maskers(tmp_path: Path) -> None:
    runs = _killed(tmp_path, "no-maskers")
    other = _project(tmp_path / "other", CONFIG)

    output = _doctor(other, runs)

    assert "withheld" not in output
    assert (_capsule(runs) / "outputs" / "stdout.txt").read_text() == EMAIL + "\n"


def test_the_warning_about_a_killed_masked_run_says_it_withholds(tmp_path: Path) -> None:
    runs = _killed(tmp_path, "capture-flag")

    warning = recover.warning_for(runs)

    assert warning is not None and "withholds" in warning


def test_a_failed_recovery_keeps_the_record_that_maskers_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no lock (where there is no flock), the record is all that says so."""
    runs = tmp_path / "runs"
    capsule = runs / "01KILLEDRUN00000000000000"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_text(EMAIL + "\n")
    (capsule / "trace.jsonl").write_text("{}\n")
    _run_lock.mark_masked(runs, capsule.name)

    def full(*args: object, **kwargs: object) -> None:
        raise OSError("No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(recover, "atomic_write_bytes", full)
        (outcome,) = recover.recover_capsules(runs, legacy=True)

    assert (outcome.status, outcome.withheld) == ("failed", True)
    assert _holding(runs) == []
    assert _run_lock.is_masked(runs, capsule.name)
    (again,) = recover.recover_capsules(runs, legacy=True)
    assert (again.status, again.withheld) == ("recovered", True)
    assert not _run_lock.is_masked(runs, capsule.name)


@pytest.mark.parametrize("config", [CONFIG, "masking: [unclosed\n", None],
                         ids=["maskers", "invalid-yaml", "directory"])
def test_recovery_from_a_project_with_maskers_withholds_a_run_with_no_record(
    tmp_path: Path, config: str | None
) -> None:
    runs = tmp_path / "runs"
    capsule = runs / "01HZZZZZZZZZZZZZZZZZZZZZZZ"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_text(EMAIL + "\n")
    (capsule / "tool-calls.jsonl").write_text(json.dumps({"to": EMAIL}) + "\n")
    here = _project(tmp_path / "here", config)
    if config is None:  # a config that cannot be read as one
        (here / ".novafabric" / "masking.yaml").mkdir(parents=True)

    output = _doctor(here, runs, "--legacy")

    assert "file(s) withheld" in output
    assert "left no record of its maskers" in output
    assert _holding(runs) == []
    _assert_withheld(capsule)


@pytest.mark.parametrize("resolved", [False, True], ids=["unknown", "resolved-none"])
def test_only_a_caller_that_resolved_the_maskers_records_that_there_are_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resolved: bool
) -> None:
    """A library caller, the SDK or an ingest never looked: recovery still asks this project."""
    runs = tmp_path / "runs"
    writer = CapsuleWriter("01KILLEDRUN00000000000000", runs, no_maskers=resolved)
    writer.open()
    writer.write_bytes("outputs/stdout.txt", EMAIL.encode())
    writer.release_lock(keep_file=True)
    monkeypatch.chdir(_project(tmp_path / "other", CONFIG))

    (outcome,) = recover.recover_capsules(runs)

    assert (outcome.status, outcome.withheld) == ("recovered", not resolved)
    assert bool(_holding(runs)) is resolved


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (None, False),
        ("masking:\n  enabled: false\n  maskers: []\n", False),
        ("masking:\n  enabled: true\n  maskers: []\n", False),
        ("masking:\n  enabled: true\n", True),  # not a config capture would accept
        (CONFIG, True),
        ("masking:\n  enabled: true\n  maskers:\n    - id: no_such_package:Nope\n", True),
        ("masking: [unclosed\n", True),
    ],
    ids=["absent", "disabled", "empty", "no-maskers-key", "configured", "unloadable", "unreadable"],
)
def test_what_counts_as_configured_maskers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str | None, expected: bool
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    if config is not None:
        (project / ".novafabric").mkdir()
        (project / ".novafabric" / "masking.yaml").write_text(config)

    assert project_maskers_configured() is expected


@pytest.mark.parametrize("mode", ["mocked", "intervention"])
def test_a_masked_replay_capsule_is_recorded_as_one_until_it_is_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    source = CaptureOrchestrator(base_dir=tmp_path / "source").run(
        command=[sys.executable, "-c", "print('x')"]
    ).capsule_dir
    spec = tmp_path / "intervention.yaml"
    if mode == "intervention":  # a mocked replay would refuse a call with no content
        (source / "model-calls.jsonl").write_text(
            json.dumps({"model_call_id": "m1", "model": "m", "status": "ok"}) + "\n"
        )
    spec.write_text(
        "target: {stream: model-calls, event_index: 0}\nmutate_payload: {model: other}\n"
    )
    monkeypatch.chdir(_project(tmp_path / "here", CONFIG))
    seen: list[bool] = []
    real = finalize.finalize_in_process_capsule

    def look(capsule_dir: Path, *args: object, **kwargs: object) -> object:
        seen.append(_run_lock.is_masked(capsule_dir.parent, capsule_dir.name))
        return real(capsule_dir, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(finalize, "finalize_in_process_capsule", look)
    flags: dict[str, object] = {"mode": mode}
    if mode == "intervention":
        flags["intervention_file"] = spec

    result = ReplayEngine(
        capsule_dir=source, flags=ReplayFlags(**flags), base_dir=tmp_path / "replays"
    ).run()

    assert seen == [True]
    assert not _run_lock.is_masked(tmp_path / "replays", result.replay_id)
