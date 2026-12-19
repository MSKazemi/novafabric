"""Only one local pytest pool runs at a time — `scripts/test-pool.sh`.

Two full xdist pools at once have ended in SIGKILL and a reboot on the maintainers'
laptop, and concurrent sessions kept starting them because nothing told one session
that another was mid-run. `make test-fast`, the scoped runs and the push gate now run
pytest through `scripts/test-pool.sh`, which holds a machine-wide lock.

Each test uses its own lock file (NOVA_TEST_POOL_LOCK) and clears
NOVA_TEST_POOL_HELD, which is set when this very suite runs under the lock.
"""

from __future__ import annotations

import os
import pathlib
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
POOL = REPO / "scripts" / "test-pool.sh"

pytestmark = pytest.mark.skipif(shutil.which("flock") is None, reason="needs flock (util-linux)")


#: Set when this suite itself runs under `make`; every test starts without them.
_WORKER_VARS = ("PYTEST_XDIST_AUTO_NUM_WORKERS", "NOVA_TEST_WORKERS", "NOVA_TEST_WORKERS_AUTO")


def _default_signals() -> None:
    """Start a child with the dispositions a user's terminal gives it, whatever started pytest.

    `nohup` (and a harness that backgrounds a run) leaves SIGHUP ignored, and an ignored signal
    is inherited through `exec`: a "default" grandchild then ignored HUP, and the HUP case of
    the forwarded-signal test timed out. TERM is reset for the same reason.
    """
    for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, signal.SIG_DFL)


def _env(lock: pathlib.Path, **extra: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("NOVA_TEST_POOL_") and k not in _WORKER_VARS
    }
    env["NOVA_TEST_POOL_LOCK"] = str(lock)
    env.update(extra)
    return env


def _pool(lock: pathlib.Path, *cmd: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(POOL), *cmd],
        capture_output=True,
        text=True,
        check=False,
        env=_env(lock, **extra),
        preexec_fn=_default_signals,
        timeout=60,
    )


def test_script_is_executable() -> None:
    assert os.access(POOL, os.X_OK), f"{POOL} is not executable"


def test_it_runs_the_command_and_returns_its_exit_status(tmp_path: pathlib.Path) -> None:
    ok = _pool(tmp_path / "lock", "bash", "-c", "echo ran; exit 0")
    assert ok.returncode == 0 and "ran" in ok.stdout
    bad = _pool(tmp_path / "lock", "bash", "-c", "exit 7")
    assert bad.returncode == 7


def _holder_argv(*cmd: str, delay: float = 0.0) -> list[str]:
    """The wrapper running *cmd*, started *delay* seconds late (a loaded machine's slow start)."""
    if not delay:
        return ["bash", str(POOL), *cmd]
    return ["bash", "-c", f'sleep {delay}; exec "$@"', "_", "bash", str(POOL), *cmd]


@pytest.mark.parametrize("delay", [0.0, 6.0], ids=["prompt-holder", "slow-holder"])
def test_a_second_pool_waits_and_gives_up_with_75(tmp_path: pathlib.Path, delay: float) -> None:
    lock = tmp_path / "lock"
    holder = subprocess.Popen(
        _holder_argv("sleep", "30", delay=delay),
        env=_env(lock),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=_default_signals,
    )
    try:
        holder_file = tmp_path / "lock.holder"
        # Until the holder has written who it is, it may not hold the lock yet, and the
        # second run would then take it. Wait for that, whatever the load.
        assert _wait_for(lambda: holder_file.exists() and holder_file.read_text(), 60), (
            "the holder never took the lock"
        )
        second = _pool(lock, "true", NOVA_TEST_POOL_WAIT="1")
    finally:
        holder.kill()
        holder.wait()
    assert second.returncode == 75, second.stderr
    assert "another test pool is running" in second.stderr
    assert re.search(r"pid \d+ since", second.stderr), "the waiting run did not say who holds it"


def test_a_nested_call_passes_straight_through(tmp_path: pathlib.Path) -> None:
    lock = tmp_path / "lock"
    inner = f"bash {POOL} echo inner-ran"
    out = _pool(lock, "bash", "-c", inner, NOVA_TEST_POOL_WAIT="1")
    assert out.returncode == 0, out.stderr
    assert "inner-ran" in out.stdout, "a nested test-pool call deadlocked on its own lock"


def test_the_command_does_not_inherit_the_lock(tmp_path: pathlib.Path) -> None:
    """A daemon a test leaves behind must not keep the lock held forever."""
    out = _pool(tmp_path / "lock", "bash", "-c", "ls /proc/self/fd")
    assert out.returncode == 0, out.stderr
    assert "9" not in out.stdout.split(), "fd 9 (the lock) leaked into the command"


def test_a_non_numeric_wait_is_refused(tmp_path: pathlib.Path) -> None:
    out = _pool(tmp_path / "lock", "true", NOVA_TEST_POOL_WAIT="soon")
    assert out.returncode == 2
    assert "not a number" in out.stderr


def test_off_runs_without_the_lock(tmp_path: pathlib.Path) -> None:
    out = _pool(tmp_path / "lock", "echo", "unlocked", NOVA_TEST_POOL_LOCK="off")
    assert out.returncode == 0 and "unlocked" in out.stdout


def test_every_local_pool_goes_through_the_lock() -> None:
    makefile = (REPO / "Makefile").read_text()
    recipe = re.search(r"^test-fast:\n\t(.*)$", makefile, re.MULTILINE)
    assert recipe and recipe.group(1).startswith("./scripts/test-pool.sh "), (
        "make test-fast no longer runs through scripts/test-pool.sh"
    )
    scoped = (REPO / "scripts" / "run-scoped-tests.sh").read_text()
    runs = re.findall(r"^\s*exec nice -n 10 (\S+)", scoped, re.MULTILINE)
    assert runs and all(r == "./scripts/test-pool.sh" for r in runs), runs
    gate = (REPO / "scripts" / "test-gate.sh").read_text()
    assert "./scripts/test-pool.sh $PYTEST" in gate, "the gate's partial tiers skip the lock"


def test_the_stop_hook_treats_a_busy_pool_as_a_skip_not_a_failure() -> None:
    hook = (REPO / "scripts" / "hooks" / "stop-scoped-tests.sh").read_text()
    assert "NOVA_TEST_POOL_WAIT=" in hook, "the Stop hook could wait on the lock forever"
    assert re.search(r"STATUS -eq 75 \]; then\n.*SKIPPED", hook), (
        "exit 75 (pool busy) would be reported to the model as failing tests"
    )


# --- the worker count is measured when the pool starts, not when it queued ----------------
#
# The Makefile, the scoped runner and the gate size the pool BEFORE test-pool.sh waits for
# the lock. A run that queued behind another pool kept the count measured while that pool
# held the memory: a gate measured at 1 worker then ran a full suite on 1 worker for 1.5 h.

#: More workers than any machine here has cores; test-workers.sh caps at nproc.
STALE = "999"
_SHOW = ("bash", "-c", "echo workers=$PYTEST_XDIST_AUTO_NUM_WORKERS")


def _after_waiting(lock: pathlib.Path, **extra: str) -> subprocess.CompletedProcess[str]:
    """Run _SHOW through the pool while another run holds the lock.

    The holder keeps the lock until the second run has said it is waiting, so the
    test does not depend on how fast this machine starts a process.
    """
    release = lock.with_name("release")
    holder = subprocess.Popen(
        _holder_argv("bash", "-c", f'until [ -e "{release}" ]; do sleep 0.05; done'),
        env=_env(lock),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=_default_signals,
    )
    err_path = lock.with_name("second.err")
    try:
        holder_file = lock.with_name(lock.name + ".holder")
        assert _wait_for(lambda: holder_file.exists() and holder_file.read_text(), 60), (
            "the holder never took the lock"
        )
        with err_path.open("w") as err:
            second = subprocess.Popen(
                ["bash", str(POOL), *_SHOW],
                env=_env(lock, **extra),
                stdout=subprocess.PIPE,
                stderr=err,
                text=True,
                preexec_fn=_default_signals,
            )
            assert _wait_for(
                lambda: (
                    "another test pool is running" in err_path.read_text()
                    or second.poll() is not None
                ),
                60,
            ), "the second run never said it was waiting"
            release.touch()
            out, _ = second.communicate(timeout=60)
    finally:
        release.touch()
        holder.wait(timeout=30)
    return subprocess.CompletedProcess(second.args, second.returncode, out, err_path.read_text())


def _workers(out: subprocess.CompletedProcess[str]) -> int:
    match = re.search(r"workers=(\d+)", out.stdout)
    assert match, (out.stdout, out.stderr)
    return int(match.group(1))


def test_a_run_that_waited_recomputes_an_automatic_count(tmp_path: pathlib.Path) -> None:
    out = _after_waiting(
        tmp_path / "lock", PYTEST_XDIST_AUTO_NUM_WORKERS=STALE, NOVA_TEST_WORKERS_AUTO="default"
    )
    assert out.returncode == 0, out.stderr
    assert "another test pool is running" in out.stderr, "the run never waited"
    assert 1 <= _workers(out) <= (os.cpu_count() or 1)
    assert f"workers {STALE} -> {_workers(out)}" in out.stderr


@pytest.mark.parametrize("mode", ["default", "gate"])
def test_both_modes_recompute(tmp_path: pathlib.Path, mode: str) -> None:
    out = _after_waiting(
        tmp_path / "lock",
        PYTEST_XDIST_AUTO_NUM_WORKERS=STALE,
        NOVA_TEST_WORKERS_AUTO=mode,
        NOVA_TEST_WORKERS="3",  # test-workers.sh's override, so the answer is known
    )
    assert out.returncode == 0, out.stderr
    assert _workers(out) == 3
    expected = "--gate" if mode == "gate" else "default"
    assert f"(test-workers.sh {expected})" in out.stderr, "sized again without the caller's mode"


def test_a_run_that_did_not_wait_keeps_its_count(tmp_path: pathlib.Path) -> None:
    out = _pool(
        tmp_path / "lock",
        *_SHOW,
        PYTEST_XDIST_AUTO_NUM_WORKERS=STALE,
        NOVA_TEST_WORKERS_AUTO="default",
    )
    assert out.returncode == 0, out.stderr
    assert _workers(out) == int(STALE)


def test_a_count_the_user_set_is_never_recomputed(tmp_path: pathlib.Path) -> None:
    out = _after_waiting(tmp_path / "lock", PYTEST_XDIST_AUTO_NUM_WORKERS=STALE)
    assert out.returncode == 0, out.stderr
    assert "another test pool is running" in out.stderr
    assert _workers(out) == int(STALE)


def test_an_unknown_mode_is_refused(tmp_path: pathlib.Path) -> None:
    out = _after_waiting(
        tmp_path / "lock", PYTEST_XDIST_AUTO_NUM_WORKERS=STALE, NOVA_TEST_WORKERS_AUTO="fast"
    )
    assert out.returncode == 2
    assert "NOVA_TEST_WORKERS_AUTO='fast'" in out.stderr


def _make_vars(**extra: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in _WORKER_VARS}
    env.update(extra)
    out = subprocess.run(
        [
            "make",
            "-s",
            "--no-print-directory",
            "--eval=_show_workers: ; @echo $(PYTEST_XDIST_AUTO_NUM_WORKERS)/$(NOVA_TEST_WORKERS_AUTO)",
            "_show_workers",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_make_marks_the_count_it_computed_and_only_that() -> None:
    computed, marker = _make_vars().split("/")
    assert computed.isdigit() and marker == "default"
    assert _make_vars(PYTEST_XDIST_AUTO_NUM_WORKERS="5") == "5/"


def test_the_scoped_runner_and_the_gate_mark_only_a_computed_count() -> None:
    """Each sets the marker in the branch where it computed the count itself."""
    for script, mode in (("run-scoped-tests.sh", "default"), ("test-gate.sh", "gate")):
        text = (REPO / "scripts" / script).read_text()
        flag = " --gate" if mode == "gate" else ""
        block = re.search(
            r'if \[ -z "\$\{PYTEST_XDIST_AUTO_NUM_WORKERS:-\}" \]; then\n'
            rf'\s+export PYTEST_XDIST_AUTO_NUM_WORKERS="\$\(\./scripts/test-workers\.sh{flag}\)"\n'
            rf"\s+export NOVA_TEST_WORKERS_AUTO={mode}\n"
            r"\s*fi\n",
            text,
        )
        assert block, f"scripts/{script} no longer marks the worker count it computes"


# --- the command's lifecycle: signals, timeout, leftovers, exit statuses ---------------------
#
# A gate ran `timeout --foreground 3300 ./scripts/test-pool.sh make test-par`. At 3300 s
# `timeout` signalled only the wrapper; pytest's controller and its xdist workers kept
# running, the wrapper's death released the lock, and the next gate started a second pool.
# These tests use real processes and real flock; none starts pytest.

_GRACE = {"NOVA_TEST_POOL_GRACE": "3"}


def _alive(pid: int) -> bool:
    """True while the process exists and is not a zombie."""
    try:
        state = pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return False
    return state != "Z"


def _wait_for(predicate: Callable[[], object], seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _read_pid(path: pathlib.Path) -> int:
    assert _wait_for(lambda: path.exists() and path.read_text().strip()), f"{path} never written"
    return int(path.read_text())


def _read_grandchild_pid(path: pathlib.Path) -> int:
    """The pid `_grandchild` wrote, once that process has become `sleep`.

    Only then are its signal dispositions final, so only then may a test signal it or read them.
    """
    pid = _read_pid(path)
    comm = pathlib.Path(f"/proc/{pid}/comm")
    assert _wait_for(lambda: comm.read_text().strip() == "sleep"), f"{pid} never ran sleep"
    return pid


def _lock_free(lock: pathlib.Path) -> bool:
    return (
        subprocess.run(["flock", "-n", str(lock), "true"], check=False, timeout=10).returncode == 0
    )


def _start(
    lock: pathlib.Path, *cmd: str, **extra: str
) -> subprocess.Popen[bytes]:  # a wrapper of its own session, so the test never signals itself
    return subprocess.Popen(
        ["bash", str(POOL), *cmd],
        env=_env(lock, **extra),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
        # a harness may start the tests with SIGINT/SIGQUIT/SIGHUP ignored; an ignored signal
        # cannot be trapped, and a user's terminal does not ignore them
        preexec_fn=_default_signals,
    )


def _stderr_has(wrapper: subprocess.Popen[bytes], text: bytes, seconds: float) -> bool:
    """Read the wrapper's stderr until `text` appears (bounded); the read bytes are kept."""
    assert wrapper.stderr is not None
    seen = getattr(wrapper, "_seen", b"")
    deadline = time.monotonic() + seconds
    while text not in seen and time.monotonic() < deadline:
        if select.select([wrapper.stderr], [], [], 0.1)[0]:
            chunk = os.read(wrapper.stderr.fileno(), 65536)
            if not chunk:
                break
            seen += chunk
    wrapper._seen = seen  # type: ignore[attr-defined]
    return text in seen


def _grandchild(
    pidfile: pathlib.Path, *, stubborn: bool = False, then: str = "wait", before_exec: str = ""
) -> str:
    """A command that starts a background grandchild, then runs `then`.

    The grandchild writes its OWN pid, and only after it has set its signal dispositions:
    a test that signals once the file exists then never races the grandchild's start-up
    (a pid taken by the parent with `$!` exists before the trap does, and under load a
    TERM sent in that gap simply kills it). `stubborn` ignores TERM, INT, QUIT and HUP;
    otherwise it takes INT and QUIT at their defaults (a background job of a
    non-interactive bash starts with them ignored). `exec` keeps the pid and the dispositions.

    The file appearing is not yet enough: until the `exec`, the grandchild is still bash, and
    bash itself ignores QUIT whatever the trap says. Read the pid with `_read_grandchild_pid`.
    `before_exec` widens that window, for the test of it.
    """
    setup = 'trap "" TERM INT QUIT HUP' if stubborn else "trap - INT QUIT"
    return f'( {setup}; echo $BASHPID > "{pidfile}"; {before_exec} exec sleep 60 ) & {then}'


def _reap(*pids: int) -> None:
    for pid in pids:
        if pid <= 0:  # 0 would signal this test run's own process group
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_a_signalled_wrapper_stops_the_group_and_keeps_the_lock_until_it_is_gone(
    tmp_path: pathlib.Path,
) -> None:
    """TERM to the wrapper must not release the lock while a descendant still runs.

    The grandchild ignores TERM, so it lives until the wrapper's SIGKILL after the grace
    period; the lock may only become free after that.
    """
    lock, pidfile = tmp_path / "lock", tmp_path / "gc.pid"
    stubborn = _grandchild(pidfile, stubborn=True)
    wrapper = _start(
        lock, "bash", "-c", f'trap "" TERM; {stubborn}', **{"NOVA_TEST_POOL_GRACE": "2"}
    )
    gc = 0
    try:
        gc = _read_grandchild_pid(pidfile)
        assert _wait_for(lambda: not _lock_free(lock)), "the wrapper never took the lock"
        wrapper.send_signal(signal.SIGTERM)
        held_while_alive = 0
        while wrapper.poll() is None:
            free = _lock_free(lock)
            still_alive = _alive(gc)  # read after the lock: alive -> dead never reverses
            assert not (free and still_alive), "the lock was free while a descendant still ran"
            held_while_alive += (not free) and still_alive
            time.sleep(0.05)
        assert held_while_alive, "never observed the grace window, so the ordering was untested"
        assert _wait_for(lambda: not _alive(gc), 5), "the grandchild outlived the wrapper"
        assert _lock_free(lock)
        assert wrapper.returncode is not None and wrapper.returncode > 0, wrapper.returncode
    finally:
        _reap(gc)
        wrapper.kill()
        wrapper.wait()


def test_a_signalled_wrapper_returns_the_commands_own_status(tmp_path: pathlib.Path) -> None:
    for body, expected in (("trap 'exit 5' TERM", 5), ("trap 'exit 0' TERM", 143), (":", 143)):
        lock, ready = tmp_path / f"lock{expected}{len(body)}", tmp_path / f"r{expected}{len(body)}"
        wrapper = _start(lock, "bash", "-c", f'{body}; touch "{ready}"; sleep 30 & wait')
        try:
            assert _wait_for(ready.exists)
            wrapper.send_signal(signal.SIGTERM)
            assert wrapper.wait(timeout=20) == expected, body
        finally:
            wrapper.kill()
            wrapper.wait()


def test_the_timeout_stops_the_group_and_exits_124(tmp_path: pathlib.Path) -> None:
    pidfile = tmp_path / "gc.pid"
    started = time.monotonic()
    out = _pool(
        tmp_path / "lock",
        "bash",
        "-c",
        _grandchild(pidfile),
        NOVA_TEST_POOL_TIMEOUT="2",
        **_GRACE,
    )
    gc = _read_pid(pidfile)
    try:
        assert out.returncode == 124, (out.returncode, out.stderr)
        assert "NOVA_TEST_POOL_TIMEOUT" in out.stderr
        assert not _alive(gc), "the descendant survived the timeout"
        assert time.monotonic() - started < 15
        assert _lock_free(tmp_path / "lock")
    finally:
        _reap(gc)


def test_the_timeout_wins_even_when_the_command_then_exits_zero(tmp_path: pathlib.Path) -> None:
    out = _pool(
        tmp_path / "lock",
        "bash",
        "-c",
        "trap 'echo all-passed; exit 0' TERM; sleep 30 & wait",
        NOVA_TEST_POOL_TIMEOUT="2",
        **_GRACE,
    )
    assert out.returncode == 124, (out.returncode, out.stderr)
    assert "all-passed" in out.stdout


def test_a_command_that_beats_the_timeout_keeps_its_status(tmp_path: pathlib.Path) -> None:
    out = _pool(tmp_path / "lock", "bash", "-c", "exit 6", NOVA_TEST_POOL_TIMEOUT="30")
    assert out.returncode == 6, out.stderr
    assert "NOVA_TEST_POOL_TIMEOUT" not in out.stderr


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("exit 0", 0),
        ("exit 3", 3),
        ("kill -KILL $$", 137),
        ("kill -TERM $$", 143),
    ],
)
def test_the_commands_real_exit_status_is_returned(
    tmp_path: pathlib.Path, script: str, expected: int
) -> None:
    out = _pool(tmp_path / "lock", "bash", "-c", script)
    assert out.returncode == expected, (out.returncode, out.stderr)


def test_a_leftover_in_the_group_is_reported_and_killed_without_changing_the_status(
    tmp_path: pathlib.Path,
) -> None:
    pidfile = tmp_path / "gc.pid"
    out = _pool(tmp_path / "lock", "bash", "-c", f'sleep 60 & echo $! > "{pidfile}"; exit 4')
    gc = _read_pid(pidfile)
    try:
        assert out.returncode == 4, out.stderr
        assert re.search(r"\b1 process\(es\) are still alive in its process group", out.stderr), (
            out.stderr
        )
        assert not _alive(gc), "a leftover outlived the pool"
    finally:
        _reap(gc)


def test_a_clean_exit_with_a_leftover_is_still_a_success(tmp_path: pathlib.Path) -> None:
    pidfile = tmp_path / "gc.pid"
    out = _pool(tmp_path / "lock", "bash", "-c", f'sleep 60 & echo $! > "{pidfile}"; exit 0')
    gc = _read_pid(pidfile)
    try:
        assert out.returncode == 0, out.stderr
        assert not _alive(gc)
    finally:
        _reap(gc)


def test_a_detached_daemon_does_not_hold_the_lock(tmp_path: pathlib.Path) -> None:
    """A daemon that starts its own session leaves the group, and must not keep the lock."""
    lock, pidfile = tmp_path / "lock", tmp_path / "daemon.pid"
    script = f'setsid sleep 30 </dev/null >/dev/null 2>&1 & echo $! > "{pidfile}"'
    out = _pool(lock, "bash", "-c", script)
    daemon = _read_pid(pidfile)
    try:
        assert out.returncode == 0, out.stderr
        assert _alive(daemon), "the daemon should have been left alone: it is not in the group"
        assert _lock_free(lock), "a detached daemon kept the pool lock held"
    finally:
        _reap(daemon)


def test_the_command_keeps_stdin_and_does_not_ignore_ctrl_c(tmp_path: pathlib.Path) -> None:
    piped = subprocess.run(
        ["bash", str(POOL), "cat"],
        input="from-stdin",
        capture_output=True,
        text=True,
        check=False,
        env=_env(tmp_path / "lock"),
        preexec_fn=_default_signals,
        timeout=30,
    )
    assert piped.returncode == 0 and piped.stdout == "from-stdin"
    out = _pool(tmp_path / "lock", "grep", "SigIgn", "/proc/self/status")
    ignored = int(out.stdout.split()[1], 16)
    assert not ignored & 0b10, "SIGINT is ignored in the command (pytest would not see Ctrl-C)"


def _ignoring_signals() -> None:
    """Start pytest the way a background job of a non-interactive shell, or `nohup`, does."""
    for sig in (signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)


def test_the_signal_tests_do_not_depend_on_how_pytest_was_started() -> None:
    """Run them in a pytest that was started with INT and HUP ignored.

    An ignored signal is inherited through `exec` and bash cannot reset it, so a wrapper started
    from such a pytest handed its command SIGINT ignored: the Ctrl-C test failed every time.
    """
    me = f"{pathlib.Path(__file__).relative_to(REPO)}::"
    wanted = (
        "test_the_command_keeps_stdin_and_does_not_ignore_ctrl_c",
        "test_every_forwarded_signal_stops_the_group",
        "test_the_grandchild_helper_publishes_its_pid_only_once_its_signals_are_set",
    )
    out = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-q",
            "--tb=short",
            *(me + name for name in wanted),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        preexec_fn=_ignoring_signals,
        timeout=180,
    )
    assert out.returncode == 0, out.stdout[-3000:] + out.stderr[-1000:]


def test_the_command_is_its_own_session_leader(tmp_path: pathlib.Path) -> None:
    out = _pool(tmp_path / "lock", "bash", "-c", "ps -o pid=,pgid=,sid= -p $$")
    pid, pgid, sid = (int(x) for x in out.stdout.split())
    assert pid == pgid == sid, out.stdout


@pytest.mark.parametrize("name", ["NOVA_TEST_POOL_TIMEOUT", "NOVA_TEST_POOL_GRACE"])
@pytest.mark.parametrize("value", ["soon", "-1", "1.5"])
def test_a_non_numeric_timeout_or_grace_is_refused(
    tmp_path: pathlib.Path, name: str, value: str
) -> None:
    out = _pool(tmp_path / "lock", "true", **{name: value})
    assert out.returncode == 2
    assert name in out.stderr


def test_a_zero_timeout_is_refused(tmp_path: pathlib.Path) -> None:
    out = _pool(tmp_path / "lock", "true", NOVA_TEST_POOL_TIMEOUT="0")
    assert out.returncode == 2


# --- the motivating scenario: the command dies, a descendant outlives it ------------------
#
# In the test above the command itself ignores TERM, so the wrapper's own wait would keep
# the lock whatever the group handling did. Here the command exits as soon as it is told to
# stop and only a grandchild refuses to: the lock must still stay held until it is dead.


def _assert_lock_held_until_the_group_is_gone(
    wrapper: subprocess.Popen[bytes], lock: pathlib.Path, gc: int
) -> None:
    held_while_alive = 0
    while wrapper.poll() is None:
        free = _lock_free(lock)
        still_alive = _alive(gc)  # read after the lock: alive -> dead never reverses
        assert not (free and still_alive), "the lock was free while a descendant still ran"
        held_while_alive += (not free) and still_alive
        time.sleep(0.05)
    assert held_while_alive, "never observed the grace window, so the ordering was untested"
    assert not _alive(gc), "the grandchild outlived the wrapper"
    assert _lock_free(lock)


@pytest.mark.parametrize("how", ["signal", "timeout"])
def test_a_dying_command_cannot_release_the_lock_ahead_of_its_stubborn_grandchild(
    tmp_path: pathlib.Path, how: str
) -> None:
    lock, pidfile = tmp_path / "lock", tmp_path / "gc.pid"
    extra = {"NOVA_TEST_POOL_GRACE": "2"}
    if how == "timeout":
        extra["NOVA_TEST_POOL_TIMEOUT"] = "2"
    wrapper = _start(lock, "bash", "-c", _grandchild(pidfile, stubborn=True), **extra)
    gc = 0
    try:
        gc = _read_grandchild_pid(pidfile)
        assert _wait_for(lambda: not _lock_free(lock)), "the wrapper never took the lock"
        if how == "signal":
            wrapper.send_signal(signal.SIGTERM)
        _assert_lock_held_until_the_group_is_gone(wrapper, lock, gc)
        assert wrapper.returncode == (124 if how == "timeout" else 143), wrapper.returncode
    finally:
        _reap(gc)
        wrapper.kill()
        wrapper.wait()


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGQUIT, signal.SIGHUP])
def test_every_forwarded_signal_stops_the_group(
    tmp_path: pathlib.Path, sig: signal.Signals
) -> None:
    lock, pidfile = tmp_path / "lock", tmp_path / "gc.pid"
    wrapper = _start(lock, "bash", "-c", _grandchild(pidfile))
    gc = 0
    try:
        gc = _read_grandchild_pid(pidfile)
        wrapper.send_signal(sig)
        assert wrapper.wait(timeout=20) == 128 + sig, wrapper.returncode
        assert not _alive(gc), f"a descendant survived SIG{sig.name}"
        assert _lock_free(lock)
    finally:
        _reap(gc)
        wrapper.kill()
        wrapper.wait()


@pytest.mark.parametrize("sigs", [("TERM", "TERM"), ("INT", "INT"), ("TERM", "INT")])
def test_a_second_signal_skips_the_rest_of_the_grace_period(
    tmp_path: pathlib.Path, sigs: tuple[str, str]
) -> None:
    lock, pidfile = tmp_path / "lock", tmp_path / "gc.pid"
    wrapper = _start(
        lock,
        "bash",
        "-c",
        _grandchild(pidfile, stubborn=True),
        NOVA_TEST_POOL_GRACE="60",
    )
    gc = 0
    try:
        gc = _read_grandchild_pid(pidfile)
        first, second = (getattr(signal, f"SIG{n}") for n in sigs)
        wrapper.send_signal(first)
        # Two signals that arrive before the first is handled are one signal: wait until
        # the wrapper has said it is stopping the group, whatever the load.
        assert _stderr_has(wrapper, b"received SIG", 20), "the wrapper never acted on the signal"
        time.sleep(0.3)  # inside the grace period: the wrapper is polling, the group is up
        assert wrapper.poll() is None and _alive(gc), "the grace period ended early"
        wrapper.send_signal(second)
        # the command itself dies of the first signal; only the grandchild needed the second
        assert wrapper.wait(timeout=15) == {"TERM": 143, "INT": 130}[sigs[0]], wrapper.returncode
        assert not _alive(gc)
        assert _lock_free(lock)
    finally:
        _reap(gc)
        wrapper.kill()
        wrapper.wait()


def test_a_signal_right_after_the_start_never_orphans_the_command(tmp_path: pathlib.Path) -> None:
    """The window between starting the command and learning its pid must not lose a signal.

    A signal there used to run the handler with no group to stop: the wrapper then waited
    for a command nobody had told to stop (or exited and left it running). The delay is
    swept so that some runs land in that window; with the fix none can fail.
    """
    marker = f"6{os.getpid()}"
    for i in range(24):
        lock = tmp_path / f"lock{i}"
        wrapper = _start(lock, "bash", "-c", f"sleep {marker} & wait")
        try:
            time.sleep(0.016 + i * 0.001)
            wrapper.send_signal(signal.SIGTERM)
            assert wrapper.wait(timeout=20) in (143, -signal.SIGTERM), (i, wrapper.returncode)
        finally:
            wrapper.kill()
            wrapper.wait()
        assert _wait_for(lambda: not _marker_alive(marker), 5), f"run {i}: the command survived"
        assert _lock_free(lock)


def _marker_alive(marker: str) -> bool:
    out = subprocess.run(["pgrep", "-f", f"sleep {marker}"], capture_output=True, check=False)
    return out.returncode == 0


def test_the_timeout_watcher_leaves_when_the_wrapper_is_killed(tmp_path: pathlib.Path) -> None:
    lock, pidfile = tmp_path / "lock", tmp_path / "gc.pid"
    wrapper = _start(lock, "bash", "-c", _grandchild(pidfile), NOVA_TEST_POOL_TIMEOUT="300")
    gc = 0
    watcher = 0
    try:
        gc = _read_grandchild_pid(pidfile)

        def find_watcher() -> int:
            out = subprocess.run(
                ["pgrep", "-P", str(wrapper.pid), "-f", "kill -USR1"],
                capture_output=True,
                text=True,
                check=False,
            )
            return int(out.stdout.split()[0]) if out.stdout.split() else 0

        assert _wait_for(lambda: find_watcher() != 0), "no timeout watcher was started"
        watcher = find_watcher()
        wrapper.kill()
        wrapper.wait()
        assert _wait_for(lambda: not _alive(watcher), 8), "the watcher outlived its wrapper"
    finally:
        _reap(gc, watcher)
        wrapper.kill()
        wrapper.wait()


def test_a_signal_before_the_command_has_its_own_group_still_stops_it(
    tmp_path: pathlib.Path,
) -> None:
    """Between the fork and setsid there is no group yet: the signal must reach the pid.

    A `setsid` that waits a second before it starts the command opens that window wide.
    """
    real = shutil.which("setsid")
    assert real
    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    started, ran = tmp_path / "shim.started", tmp_path / "command.ran"
    shim = shim_dir / "setsid"
    shim.write_text(f'#!/bin/sh\necho $$ > "{started}"\nsleep 2\nexec {real} "$@"\n')
    shim.chmod(0o755)
    wrapper = _start(
        tmp_path / "lock",
        "bash",
        "-c",
        f'touch "{ran}"; sleep 60',
        PATH=f"{shim_dir}:{os.environ['PATH']}",
    )
    try:
        assert _wait_for(lambda: started.exists() and started.read_text().strip()), "no shim"
        wrapper.send_signal(signal.SIGTERM)
        assert wrapper.wait(timeout=10) == 143, wrapper.returncode
        time.sleep(2.5)  # the shim's sleep is over: a command that was not stopped has started
        assert not ran.exists(), "the command started after the wrapper was told to stop"
        assert _lock_free(tmp_path / "lock")
    finally:
        wrapper.kill()
        wrapper.wait()
        _reap(*(int(x) for x in [started.read_text()] if x.strip()))


def test_a_signal_during_the_sweep_after_a_normal_exit_means_stop_now(
    tmp_path: pathlib.Path,
) -> None:
    """The command has exited 4; its stubborn leftover would get a 60 s grace period."""
    lock, pidfile = tmp_path / "lock", tmp_path / "gc.pid"
    wrapper = _start(
        lock,
        "bash",
        "-c",
        _grandchild(pidfile, stubborn=True, then="exit 4"),
        NOVA_TEST_POOL_GRACE="60",
    )
    gc = 0
    try:
        gc = _read_grandchild_pid(pidfile)
        # the command is gone and the wrapper is waiting out the leftover's grace period
        assert _stderr_has(wrapper, b"still alive in its process group", 20)
        time.sleep(0.3)
        assert wrapper.poll() is None and _alive(gc), "the sweep did not wait for the leftover"
        started = time.monotonic()
        wrapper.send_signal(signal.SIGTERM)
        assert wrapper.wait(timeout=15) == 4, wrapper.returncode
        assert time.monotonic() - started < 10
        assert not _alive(gc)
        assert _lock_free(lock)
    finally:
        _reap(gc)
        wrapper.kill()
        wrapper.wait()


@pytest.mark.parametrize(
    ("before_exec", "starts"), [("", 15), ("sleep 0.3;", 2)], ids=["as-used", "slow-exec"]
)
def test_the_grandchild_helper_publishes_its_pid_only_once_its_signals_are_set(
    tmp_path: pathlib.Path, before_exec: str, starts: int
) -> None:
    """Regression: a pid written by the parent exists before the grandchild's trap does.

    A signal sent as soon as the file appeared then killed a "stubborn" grandchild that had
    not yet started ignoring it (11 of 30 starts under load), and the wrapper rightly
    exited at once; one test failed in a full run for that reason. The reverse gap exists
    after the file appears: until it execs, the grandchild is bash, which ignores QUIT itself
    (seen on CI as a non-stubborn grandchild that "ignored" QUIT). The mask is read the way
    every signal test reads the pid, and `slow-exec` holds that gap open so it cannot pass
    by luck.
    """
    ign = {"TERM": 15, "INT": 2, "QUIT": 3, "HUP": 1}  # signal number; bit = number - 1
    for i in range(starts):
        for stubborn in (True, False):
            pidfile = tmp_path / f"gc{i}-{stubborn}.pid"
            leader = subprocess.Popen(
                ["bash", "-c", _grandchild(pidfile, stubborn=stubborn, before_exec=before_exec)],
                start_new_session=True,
                preexec_fn=_default_signals,
            )
            gc = 0
            try:
                gc = _read_grandchild_pid(pidfile)
                status = pathlib.Path(f"/proc/{gc}/status").read_text()
                mask = int(
                    next(x for x in status.splitlines() if x.startswith("SigIgn")).split()[1], 16
                )
                ignored = {name for name, num in ign.items() if mask >> (num - 1) & 1}
                assert ignored == ({"TERM", "INT", "QUIT", "HUP"} if stubborn else set()), (
                    stubborn,
                    ignored,
                )
            finally:
                _reap(gc)
                leader.kill()
                leader.wait()
