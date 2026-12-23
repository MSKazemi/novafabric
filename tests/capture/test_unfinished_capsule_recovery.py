"""A capsule that is not finished is private, and ``nova doctor --recover`` redacts a killed run's.

Streams are appended raw and redacted by finalize. A run killed before it leaves raw records
in its capsule directory. This is the first phase of the answer (the write path is not
changed):

* while a capsule is unfinished its directory is 0700 and its streams 0600; a finished
  capsule has the modes it always had;
* the run holds a lock beside the capsule for as long as the orchestrator or a hooked
  workload process is alive, so a run that is still alive is never recovered, even when
  ``nova capture`` itself was killed and the workload is not;
* ``nova doctor --recover`` redacts a killed run's files through the capture scanner, marks the
  capsule, and replaces a raw file only after the redacted one is fsynced; on any failure the
  raw file is kept and the failure is reported;
* the next ``nova capture`` only warns and names that command; it rewrites nothing.

The honest limit, stated by every test that kills a run: until recovery, the raw secret is
still on disk, in a directory only its owner can enter.

Real ``nova capture`` subprocesses for the kills; the recovery's failures are driven in-process.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import stat
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from novafabric.capture.capsule import CapsuleWriter

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes, flock and kills")

CANARY = ("sk-p" + "roj-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh")
NOVA = [sys.executable, "-m", "novafabric.cli.main"]
TIMEOUT_S = 120

WORKLOAD = textwrap.dedent(
    """
    import json, os, stat, sys, time
    d = os.environ["NOVAFABRIC_CAPSULE_DIR"]
    out = os.environ["PROBE_OUT"]
    with open(os.path.join(d, "tool-calls.jsonl"), "a") as f:
        f.write(json.dumps({"tool": "t", "args": {"api_key": os.environ["CANARY"]}}) + "\\n")
    modes = {"dir": stat.S_IMODE(os.stat(d).st_mode)}
    for name in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl"):
        modes[name] = stat.S_IMODE(os.stat(os.path.join(d, name)).st_mode)
    with open(out + ".modes", "w") as f:
        json.dump(modes, f)
    with open(out + ".pid", "w") as f:
        f.write(str(os.getpid()))
    if os.environ.get("CHILD") == "1":
        import subprocess
        child = subprocess.Popen(  # close_fds=True, the default: the lock is not inherited
            [sys.executable, "-c", "import time; time.sleep(300)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        with open(out + ".child", "w") as f:
            f.write(str(child.pid))
    open(out + ".ready", "w").close()
    if os.environ.get("HOLD") == "1":
        time.sleep(300)
    """
)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    e = {k: v for k, v in os.environ.items() if not k.startswith("NOVAFABRIC_")}
    e.update(
        NOVAFABRIC_HOME=str(tmp_path / "home"),
        CANARY=CANARY,
        PROBE_OUT=str(tmp_path / "probe"),
        COLUMNS="300",
        PYTHONPATH=os.pathsep.join(p for p in sys.path if p),
    )
    return e


@pytest.fixture
def store(tmp_path: Path) -> Path:
    path = tmp_path / "store"
    path.mkdir()
    return path


def _capture(store: Path, env: dict[str, str], *, hold: bool) -> subprocess.Popen[bytes]:
    script = store.parent / "workload.py"
    script.write_text(WORKLOAD)
    run_env = {**env, "HOLD": "1" if hold else "0"}
    return subprocess.Popen(
        [*NOVA, "capture", "--output-dir", str(store), sys.executable, str(script)],
        env=run_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )


def _wait_ready(env: dict[str, str]) -> int:
    ready = Path(env["PROBE_OUT"] + ".ready")
    deadline = time.monotonic() + TIMEOUT_S
    while not ready.exists():
        assert time.monotonic() < deadline, "the workload never started"
        time.sleep(0.1)
    return int(Path(env["PROBE_OUT"] + ".pid").read_text())


def _kill(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _doctor(store: Path, env: dict[str, str], *flags: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*NOVA, "doctor", "--recover", "--capsules", str(store), *flags],
        env=env, capture_output=True, text=True, timeout=TIMEOUT_S,
    )


def _capsule(store: Path) -> Path:
    (found,) = [p for p in store.iterdir() if p.is_dir()]
    return found


def _holders(root: Path) -> list[str]:
    """Every file under *root* whose bytes contain the canary."""
    return sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and not p.is_symlink() and CANARY.encode() in p.read_bytes()
    )


@pytest.fixture
def killed(store: Path, env: dict[str, str]) -> Iterator[Path]:
    """A capsule whose ``nova capture`` and workload were both killed with SIGKILL."""
    proc = _capture(store, env, hold=True)
    workload = _wait_ready(env)
    _kill(proc.pid)
    _kill(workload)
    proc.wait(TIMEOUT_S)
    _wait_group_gone(workload)
    time.sleep(0.3)  # the kernel closes their files
    yield _capsule(store)


# ── (a) modes ────────────────────────────────────────────────────────────────────────────────


def test_a_new_capsule_is_private_while_it_is_unfinished(tmp_path: Path) -> None:
    writer = CapsuleWriter(run_id="01TESTRUNPRIVATE0000000000", base_dir=tmp_path)
    writer.open()
    capsule = writer.capsule_dir
    assert stat.S_IMODE(capsule.stat().st_mode) == 0o700
    for name in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl"):
        assert stat.S_IMODE((capsule / name).stat().st_mode) == 0o600, name


def test_a_directory_that_already_exists_keeps_its_mode(tmp_path: Path) -> None:
    """A capsule directory a runner made (and mounted into a container) is not narrowed."""
    existing = tmp_path / "01TESTRUNEXISTING000000000"
    existing.mkdir(mode=0o755)
    existing.chmod(0o755)
    writer = CapsuleWriter(run_id=existing.name, base_dir=tmp_path)
    writer.open()
    assert stat.S_IMODE(existing.stat().st_mode) == 0o755
    assert stat.S_IMODE((existing / "tool-calls.jsonl").stat().st_mode) != 0o600


def test_a_finished_capsule_has_the_modes_it_always_had(
    store: Path, env: dict[str, str]
) -> None:
    proc = _capture(store, env, hold=False)
    out, _ = proc.communicate(timeout=TIMEOUT_S)
    assert proc.returncode == 0, out.decode()
    seen = json.loads(Path(env["PROBE_OUT"] + ".modes").read_text())
    assert seen["dir"] == 0o700, seen  # unfinished, as the workload saw it
    assert seen["tool-calls.jsonl"] == 0o600, seen
    old = os.umask(0)
    os.umask(old)
    capsule = _capsule(store)
    assert stat.S_IMODE(capsule.stat().st_mode) == 0o777 & ~old
    for name in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl"):
        assert stat.S_IMODE((capsule / name).stat().st_mode) == 0o666 & ~old, name
    assert not list(store.glob(".*.capture.lock")), "a finished run leaves no lock behind"
    assert _holders(capsule) == []


# ── (c) recovery of a killed run ─────────────────────────────────────────────────────────────


def test_a_killed_run_leaves_the_secret_on_disk_in_a_private_directory(killed: Path) -> None:
    """The honest limit, pinned: nothing redacts it until recovery; only the owner can enter."""
    assert _holders(killed) == ["tool-calls.jsonl"]
    assert stat.S_IMODE(killed.stat().st_mode) == 0o700
    assert stat.S_IMODE((killed / "tool-calls.jsonl").stat().st_mode) == 0o600


def test_doctor_recover_redacts_a_killed_runs_streams_and_marks_the_capsule(
    killed: Path, store: Path, env: dict[str, str]
) -> None:
    done = _doctor(store, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "recovered" in done.stdout
    assert _holders(killed) == []
    kept = (killed / "tool-calls.jsonl").read_text()
    assert "tool" in kept and "[REDACTED" in kept  # evidence kept, secret masked
    note = json.loads((killed / "recovered.json").read_text())
    assert "killed before finalize" in note["reason"]
    assert (killed / "redaction-proof.json").exists()
    assert not [p for p in killed.rglob("*") if ".recover" in p.name], "no staging left"


def test_recovering_twice_changes_nothing_the_second_time(
    killed: Path, store: Path, env: dict[str, str]
) -> None:
    assert _doctor(store, env).returncode == 0
    before = {p.name: p.read_bytes() for p in killed.iterdir() if p.is_file()}
    second = _doctor(store, env)
    assert second.returncode == 0
    assert {p.name: p.read_bytes() for p in killed.iterdir() if p.is_file()} == before


# ── (d) a run that is alive is never touched ─────────────────────────────────────────────────


def test_a_run_that_is_alive_is_left_alone(store: Path, env: dict[str, str]) -> None:
    proc = _capture(store, env, hold=True)
    workload = _wait_ready(env)
    try:
        capsule = _capsule(store)
        before = (capsule / "tool-calls.jsonl").read_bytes()
        done = _doctor(store, env)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "running" in done.stdout
        assert (capsule / "tool-calls.jsonl").read_bytes() == before
        assert not (capsule / "recovered.json").exists()
    finally:
        _kill(proc.pid)
        _kill(workload)
        proc.wait(TIMEOUT_S)


def test_a_workload_that_outlives_a_killed_nova_capture_is_still_alive(
    store: Path, env: dict[str, str]
) -> None:
    """Not a pid check: nova capture is gone, its workload is still appending."""
    proc = _capture(store, env, hold=True)
    workload = _wait_ready(env)
    try:
        _kill(proc.pid)
        proc.wait(TIMEOUT_S)
        time.sleep(0.3)
        capsule = _capsule(store)
        before = (capsule / "tool-calls.jsonl").read_bytes()
        done = _doctor(store, env)
        assert "running" in done.stdout, done.stdout
        assert (capsule / "tool-calls.jsonl").read_bytes() == before
    finally:
        _kill(workload)


def test_a_capsule_with_no_lock_is_skipped_unless_legacy_is_asked(
    killed: Path, store: Path, env: dict[str, str]
) -> None:
    for lock in store.glob(".*.capture.lock"):
        lock.unlink()  # a run an older nova started
    before = (killed / "tool-calls.jsonl").read_bytes()
    skipped = _doctor(store, env)
    assert skipped.returncode == 0
    assert "--legacy" in skipped.stdout
    assert (killed / "tool-calls.jsonl").read_bytes() == before
    forced = _doctor(store, env, "--legacy")
    assert forced.returncode == 0, forced.stdout + forced.stderr
    assert _holders(killed) == []


# ── failures keep the raw file ───────────────────────────────────────────────────────────────


def _killed_capsule(store: Path, name: str = "01KILLEDRUN00000000000000") -> Path:
    """A capsule a killed run left, without starting a process: unlocked lock, raw streams."""
    capsule = store / name
    capsule.mkdir(mode=0o700)
    for stream in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl"):
        (capsule / stream).write_text(json.dumps({"stream": stream, "key": CANARY}) + "\n")
    (store / f".{name}.capture.lock").touch(mode=0o600)
    return capsule


def test_a_failed_scan_keeps_every_raw_file_and_says_so(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture import recover
    from novafabric.capture.secrets import SecretScannerV0

    capsule = _killed_capsule(store)
    before = {p.name: p.read_bytes() for p in capsule.iterdir()}

    def boom(self: object) -> None:
        raise RuntimeError("scanner failed")

    monkeypatch.setattr(SecretScannerV0, "scan_and_redact", boom)
    (outcome,) = recover.recover_capsules(store)
    assert outcome.status == "failed"
    assert "scanner failed" in outcome.detail
    assert {p.name: p.read_bytes() for p in capsule.iterdir()} == before
    assert not [p for p in capsule.rglob("*") if ".recover" in p.name]


def test_a_failed_fsync_keeps_every_raw_file(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture import recover

    capsule = _killed_capsule(store)
    before = {p.name: p.read_bytes() for p in capsule.iterdir()}

    def no_fsync(fd: int) -> None:
        raise OSError(5, "I/O error")

    monkeypatch.setattr(recover.os, "fsync", no_fsync)
    (outcome,) = recover.recover_capsules(store)
    assert outcome.status == "failed"
    assert {p.name: p.read_bytes() for p in capsule.iterdir()} == before


def test_a_rename_that_fails_keeps_the_raw_file_and_leaves_no_temporary(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture import recover

    capsule = _killed_capsule(store)
    real_replace = os.replace

    def flaky(src: str | os.PathLike[str], dst: str | os.PathLike[str], **kw: object) -> None:
        if Path(dst).name == "model-calls.jsonl":
            raise OSError(28, "No space left on device")
        real_replace(src, dst, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(recover.os, "replace", flaky)
    (outcome,) = recover.recover_capsules(store)
    assert outcome.status == "failed"
    assert "No space left" in outcome.detail
    assert CANARY in (capsule / "model-calls.jsonl").read_text()  # kept, raw
    assert not [p.name for p in capsule.iterdir() if "nf-tmp" in p.name]


def test_a_symlink_in_a_killed_capsule_is_never_followed(store: Path, tmp_path: Path) -> None:
    from novafabric.capture import recover

    capsule = _killed_capsule(store)
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched " + CANARY)
    (capsule / "outputs").mkdir(exist_ok=True)
    (capsule / "outputs" / "link.txt").symlink_to(outside)
    recover.recover_capsules(store)
    assert outside.read_text() == "untouched " + CANARY


# ── recovery covers every file, not only the main scan's list ────────────────────────────────


def test_recovery_redacts_the_files_the_main_scan_does_not_list(store: Path) -> None:
    from novafabric.capture import recover

    capsule = _killed_capsule(store)
    (capsule / "tool-permission-events.jsonl").write_text(json.dumps({"why": CANARY}) + "\n")
    (capsule / "extensions").mkdir()
    (capsule / "extensions" / "report.json").write_text(json.dumps({"note": CANARY}))
    (outcome,) = recover.recover_capsules(store)
    assert outcome.status == "recovered", outcome
    assert _holders(capsule) == []


def test_a_killed_run_with_records_only_in_an_event_stream_is_recovered(store: Path) -> None:
    from novafabric.capture import recover

    capsule = _killed_capsule(store)
    for stream in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl"):
        (capsule / stream).write_text("")
    (capsule / "tool-permission-events.jsonl").write_text(json.dumps({"why": CANARY}) + "\n")
    (outcome,) = recover.recover_capsules(store)
    assert outcome.status == "recovered", outcome
    assert _holders(capsule) == []


def test_a_capture_that_dies_after_its_manifest_leaves_no_raw_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``capsule.yaml`` is written after the main scan, so that scan covers every stream:
    a run killed between the manifest and the residual pass leaks nothing."""
    from novafabric.capture import finalize

    class Killed(BaseException):
        pass

    def die(*args: object, **kwargs: object) -> None:
        raise Killed

    writer = CapsuleWriter(run_id="01MAINSCAN0000000000000000", base_dir=tmp_path)
    writer.open()
    capsule = writer.capsule_dir
    (capsule / "tool-permission-events.jsonl").write_text(json.dumps({"why": CANARY}) + "\n")
    monkeypatch.setattr(finalize, "finalize_capsule", die)
    with pytest.raises(Killed):
        finalize.finalize_in_process_capsule(
            capsule, {"run_id": writer.capsule_dir.name}, run_id=capsule.name, writer=writer
        )
    assert (capsule / "capsule.yaml").exists()
    assert _holders(capsule) == []


# ── (d) recovery holds the lock, and does not guess about a workload it cannot see ───────────


def test_recovery_holds_the_lock_while_it_rewrites(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture import _run_lock, recover
    from novafabric.capture.secrets import SecretScannerV0

    capsule = _killed_capsule(store)
    lock = _run_lock.lock_path(store, capsule.name)
    real = SecretScannerV0.scan_and_redact
    held: list[bool] = []

    def watched(self: SecretScannerV0) -> dict[str, object]:
        held.append(_run_lock.is_held(lock))
        return real(self)

    monkeypatch.setattr(SecretScannerV0, "scan_and_redact", watched)
    (outcome,) = recover.recover_capsules(store)
    assert outcome.status == "recovered", outcome
    assert held == [True]
    assert not lock.exists()


def test_a_killed_run_whose_workload_ran_elsewhere_needs_legacy(store: Path) -> None:
    """A container or batch job does not hold the lock: it may still be writing."""
    from novafabric.capture import recover

    writer = CapsuleWriter(run_id="01DETACHEDRUN0000000000000", base_dir=store, private=False)
    writer.open()
    capsule = writer.capsule_dir
    (capsule / "tool-calls.jsonl").write_text(json.dumps({"key": CANARY}) + "\n")
    assert writer.lock_fd is not None
    os.close(writer.lock_fd)  # nova capture was killed; the container may live on

    (outcome,) = recover.recover_capsules(store)
    assert outcome.status == "detached", outcome
    assert "--legacy" in outcome.detail
    assert _holders(capsule) == ["tool-calls.jsonl"]
    assert recover.unrecovered_capsules(store) == [capsule.name]
    (forced,) = recover.recover_capsules(store, legacy=True)
    assert forced.status == "recovered", forced
    assert _holders(capsule) == []


def test_a_failed_legacy_recovery_leaves_the_capsule_without_a_lock(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure must not turn a "no lock" capsule into one recovery takes unasked."""
    from novafabric.capture import recover
    from novafabric.capture.secrets import SecretScannerV0

    capsule = _killed_capsule(store)
    (store / f".{capsule.name}.capture.lock").unlink()

    def boom(self: object) -> None:
        raise RuntimeError("scanner failed")

    monkeypatch.setattr(SecretScannerV0, "scan_and_redact", boom)
    (outcome,) = recover.recover_capsules(store, legacy=True)
    assert outcome.status == "failed"
    assert not list(store.glob(".*.capture.lock"))


# ── the lock is taken, or there is no lock file ──────────────────────────────────────────────


def _flaky_flock(monkeypatch: pytest.MonkeyPatch, failures: int) -> None:
    """Make the first *failures* exclusive locks fail, as under a concurrent ``is_held`` probe."""
    from novafabric.capture import _run_lock

    real = _run_lock.fcntl.flock
    left = [failures]

    def flaky(fd: int, operation: int) -> None:
        if operation & _run_lock.fcntl.LOCK_EX and left[0] > 0:
            left[0] -= 1
            raise BlockingIOError(11, "Resource temporarily unavailable")
        real(fd, operation)

    monkeypatch.setattr(_run_lock.fcntl, "flock", flaky)


def test_a_probe_in_the_way_does_not_stop_a_run_from_taking_its_lock(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture import _run_lock

    _flaky_flock(monkeypatch, 2)
    fd = _run_lock.take(store, "01LOCKRETRY000000000000000")
    assert fd is not None
    try:
        assert _run_lock.is_held(_run_lock.lock_path(store, "01LOCKRETRY000000000000000"))
    finally:
        _run_lock.release(store, "01LOCKRETRY000000000000000", fd)


def test_a_lock_that_cannot_be_taken_leaves_no_lock_file(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unlocked lock file reads as a dead run: recovery would rewrite a live one."""
    from novafabric.capture import _run_lock

    _flaky_flock(monkeypatch, 10_000)
    assert _run_lock.take(store, "01LOCKFAILS000000000000000") is None
    assert not list(store.glob(".*.capture.lock"))


def test_failing_to_take_another_runs_lock_leaves_its_file(store: Path) -> None:
    from novafabric.capture import _run_lock

    held = _run_lock.take(store, "01LOCKOTHER000000000000000")
    assert held is not None
    try:
        assert _run_lock.take(store, "01LOCKOTHER000000000000000") is None
        assert _run_lock.lock_path(store, "01LOCKOTHER000000000000000").exists()
    finally:
        _run_lock.release(store, "01LOCKOTHER000000000000000", held)


def test_a_run_that_finishes_before_recovery_locks_it_is_not_rewritten(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its redaction proof is part of what finalize sealed."""
    from novafabric.capture import _run_lock, recover

    capsule = _killed_capsule(store)
    real = _run_lock.take

    def finishes_first(root: Path, run_id: str) -> int | None:
        (capsule / "capsule.yaml").write_text("run_id: x\n")
        (capsule / "redaction-proof.json").write_text("sealed proof\n")
        return real(root, run_id)

    monkeypatch.setattr(_run_lock, "take", finishes_first)
    (outcome,) = recover.recover_capsules(store)
    assert outcome.status == "finished", outcome
    assert (capsule / "redaction-proof.json").read_text() == "sealed proof\n"
    assert not (capsule / "recovered.json").exists()
    assert not list(store.glob(".*.capture.lock"))


@pytest.mark.parametrize("name", ["....capture.lock", "..capture.lock", ".capture.lock"])
def test_a_lock_file_name_never_points_recovery_outside_a_capsule(
    tmp_path: Path, store: Path, name: str
) -> None:
    """``....capture.lock`` names ``..``; ``.capture.lock`` names the store itself."""
    from novafabric.capture import recover

    victims = [tmp_path / "tool-calls.jsonl", store / "tool-calls.jsonl"]
    for victim in victims:
        victim.write_text(json.dumps({"key": CANARY}) + "\n")
    (store / name).touch()
    assert recover.unrecovered_capsules(store) == []
    assert recover.recover_capsules(store) == []
    for victim in victims:
        assert CANARY in victim.read_text()
    assert not (tmp_path / "recovered.json").exists()
    assert not (store / "recovered.json").exists()


def _wait_group_gone(pgid: int) -> None:
    deadline = time.monotonic() + TIMEOUT_S
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        assert time.monotonic() < deadline, "the process group never ended"
        time.sleep(0.1)


def test_a_child_that_did_not_inherit_the_lock_still_keeps_the_run_alive(
    store: Path, env: dict[str, str]
) -> None:
    proc = _capture(store, {**env, "CHILD": "1"}, hold=True)
    workload = _wait_ready(env)
    child = int(Path(env["PROBE_OUT"] + ".child").read_text())
    try:
        _kill(proc.pid)
        _kill(workload)
        proc.wait(TIMEOUT_S)
        time.sleep(0.3)
        capsule = _capsule(store)
        before = (capsule / "tool-calls.jsonl").read_bytes()
        done = _doctor(store, env)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "running" in done.stdout, done.stdout
        assert (capsule / "tool-calls.jsonl").read_bytes() == before
    finally:
        _kill(child)
    _wait_group_gone(workload)  # the workload led its own group
    done = _doctor(store, env)
    assert "recovered" in done.stdout, done.stdout + done.stderr
    assert _holders(capsule) == []


def test_legacy_overrides_a_live_process_group(store: Path) -> None:
    """A process group id can be reused, so the owner must be able to say the run is dead."""
    from novafabric.capture import recover

    capsule = _killed_capsule(store)
    other = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True
    )
    try:
        (store / f".{capsule.name}.capture.lock").write_text(
            f"host {socket.gethostname()}\npgid {other.pid}\n"
        )
        assert recover.unrecovered_capsules(store) == []
        (outcome,) = recover.recover_capsules(store)
        assert outcome.status == "running", outcome
        assert "--legacy" in outcome.detail
        (forced,) = recover.recover_capsules(store, legacy=True)
        assert forced.status == "recovered", forced
    finally:
        other.kill()
        other.wait(TIMEOUT_S)


def test_a_lock_records_the_host_of_its_run(store: Path) -> None:
    from novafabric.capture import _run_lock

    fd = _run_lock.take(store, "01LOCKHOST0000000000000000")
    try:
        text = _run_lock.lock_path(store, "01LOCKHOST0000000000000000").read_text()
        assert f"host {socket.gethostname()}\n" in text
    finally:
        _run_lock.release(store, "01LOCKHOST0000000000000000", fd)


def test_a_run_started_on_another_host_needs_legacy(store: Path) -> None:
    """On shared storage a node-local flock is not seen here: the run may be alive there."""
    from novafabric.capture import recover

    capsule = _killed_capsule(store)
    (store / f".{capsule.name}.capture.lock").write_text(f"host not-{socket.gethostname()}\n")
    (outcome,) = recover.recover_capsules(store)
    assert outcome.status == "detached", outcome
    assert "host" in outcome.detail and "--legacy" in outcome.detail
    assert _holders(capsule) != []
    (forced,) = recover.recover_capsules(store, legacy=True)
    assert forced.status == "recovered", forced
    assert _holders(capsule) == []


# ── (e) the next capture only warns ──────────────────────────────────────────────────────────


def test_the_next_capture_warns_and_names_the_command_and_rewrites_nothing(
    killed: Path, store: Path, env: dict[str, str]
) -> None:
    before = {p.name: p.read_bytes() for p in killed.iterdir() if p.is_file()}
    proc = subprocess.run(
        [*NOVA, "capture", "--output-dir", str(store), sys.executable, "-c", "pass"],
        env=env, capture_output=True, text=True, timeout=TIMEOUT_S,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = " ".join((proc.stdout + proc.stderr).split())
    assert text.count("nova doctor --recover") == 1, text
    assert killed.name in text
    assert {p.name: p.read_bytes() for p in killed.iterdir() if p.is_file()} == before
