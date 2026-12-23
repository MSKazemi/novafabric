"""ADR-0367: hermetic replay counts blocked connections from outside the process.

Pure tests: the strace command prefix, the log parser and the result's counting fields.
The end-to-end counts are in ``test_hermetic_replay.py``.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

from novafabric.cli.replay import _print_hermetic
from novafabric.replay._hermetic import (
    HermeticSandbox,
    count_refused_connects,
    strace_prefix,
)

GOLDEN = """\
1234 connect(3, {sa_family=AF_INET, sin_port=htons(9), sin_addr=inet_addr("192.0.2.1")}, 16) = -1 ENETUNREACH (Network is unreachable)
1235 connect(4, {sa_family=AF_INET6, sin6_port=htons(80), sin6_flowinfo=htonl(0), inet_pton(AF_INET6, "2001:db8::1", &sin6_addr), sin6_scope_id=0}, 28) = -1 EACCES (Permission denied)
1235 connect(5, {sa_family=AF_UNIX, sun_path="/run/x"}, 110) = -1 ENOENT (No such file or directory)
1236 connect(3, {sa_family=AF_INET, sin_port=htons(80), sin_addr=inet_addr("127.0.0.1")}, 16) = 0
1237  connect(3, {sa_family=AF_INET, sin_port=htons(9), sin_addr=inet_addr("192.0.2.2")}, 16) = -1 EHOSTUNREACH (No route to host)
1237  connect(3, {sa_family=AF_INET, sin_port=htons(9), sin_addr=inet_addr("192.0.2.3")}, 16) = -1 EPERM (Operation not permitted)
1238 connect(3, {sa_family=AF_INET, sin_port=htons(80), sin_addr=inet_addr("127.0.0.1")}, 16) = -1 EINPROGRESS (Operation now in progress)
1238 connect(3, {sa_family=AF_INET, sin_port=htons(81), sin_addr=inet_addr("127.0.0.1")}, 16) = -1 ECONNREFUSED (Connection refused)
1239 connect(3, {sa_family=AF_UNIX, sun_path="connect(9, {sa_family=AF_INET,) = -1 ENETUNREACH "}, 110) = -1 ENOENT (No such file or directory)
this line is not strace output
"""


def test_the_strace_prefix_traces_failed_connects_outside_the_sandbox() -> None:
    assert strace_prefix("/usr/bin/strace", Path("/tmp/x/log")) == [
        "/usr/bin/strace", "-f", "-qq", "--seccomp-bpf",
        "-e", "trace=connect", "-e", "status=failed",
        "-o", "/tmp/x/log", "--",
    ]


def test_only_inet_connects_the_sandbox_refused_are_counted() -> None:
    # ENETUNREACH, EACCES, EHOSTUNREACH, EPERM. Not EINPROGRESS (still under way), not
    # ECONNREFUSED (nothing listening), not a unix path that spells a counted line.
    assert count_refused_connects(GOLDEN) == 4


def test_an_empty_log_is_zero_connects_not_unmeasured() -> None:
    assert count_refused_connects("") == 0


def test_the_hermetic_block_says_counted_by_strace_when_it_is() -> None:
    sandbox = HermeticSandbox(bwrap="/usr/bin/bwrap", version="0.9.0")

    counted = sandbox.describe(connections_blocked=3)
    assert counted["counting"] == "strace"
    assert counted["connections_blocked"] == 3


def test_the_hermetic_block_keeps_null_when_nothing_was_counted() -> None:
    sandbox = HermeticSandbox(bwrap="/usr/bin/bwrap", version="0.9.0")

    not_counted = sandbox.describe()
    assert not_counted["counting"] == "none"
    assert not_counted["connections_blocked"] is None  # not measured is never 0


@pytest.mark.parametrize(
    ("blocked", "said"),
    [
        (2, "blocked connect() calls counted from outside the process: 2 (counting: strace)"),
        (None, "blocked attempts are not counted from outside the process (counting: none)"),
    ],
)
def test_the_summary_line_says_what_was_counted(
    blocked: int | None, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    sandbox = HermeticSandbox(bwrap="/usr/bin/bwrap", version="0.9.0")

    _print_hermetic(sandbox.describe(connections_blocked=blocked))

    assert said in " ".join(capsys.readouterr().out.split())


# ── strace is bwrap's parent: it has to die with nova ──


def _running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] not in ("Z", "X")


def _wait_for(condition: Any, seconds: float = 30) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG is Linux")
def test_the_traced_command_dies_when_nova_is_killed(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    workload = (
        "import os, time\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    nova = (
        "import os, subprocess, sys\n"
        "from novafabric.replay._hermetic import die_with_parent_prefix\n"
        "subprocess.run([*die_with_parent_prefix(os.getpid()),"
        f" sys.executable, '-c', {workload!r}])\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", nova])
    pid = 0
    try:
        assert _wait_for(lambda: pid_file.exists() and pid_file.read_text())
        pid = int(pid_file.read_text())
        proc.kill()
        proc.wait()
        assert _wait_for(lambda: not _running(pid), 10), "the workload outlived nova"
    finally:
        proc.kill()
        if pid and _running(pid):
            os.kill(pid, signal.SIGKILL)


# ── strace is used only when it can trace this sandbox ──

_COMMAND = ["/usr/bin/bwrap", "--", "agent"]


def _trace(writable: Path, *, probe_exit: int, probes: list[list[str]]) -> Any:
    def run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        probes.append(argv)
        return subprocess.CompletedProcess(argv, probe_exit, "", "")

    sandbox = HermeticSandbox(bwrap="/usr/bin/bwrap", version="0.9.0")
    return sandbox.trace_connects(
        _COMMAND, writable=[writable], which=lambda _name: "/usr/bin/strace", run=run
    )


def _log(command: list[str]) -> Path:
    return Path(command[command.index("-o") + 1])


def test_strace_is_tried_on_the_sandbox_before_it_wraps_the_command(tmp_path: Path) -> None:
    probes: list[list[str]] = []

    trace = _trace(tmp_path, probe_exit=0, probes=probes)

    (probe,) = probes
    assert "/usr/bin/strace" in probe and "/usr/bin/bwrap" in probe and probe[-1] == "true"
    assert "/usr/bin/strace" in trace.command
    assert trace.command[-len(_COMMAND):] == _COMMAND
    log = _log(trace.command)
    log.write_text(GOLDEN)
    assert trace.blocked() == count_refused_connects(GOLDEN)
    assert not log.exists()


def test_a_traced_run_that_left_no_log_is_not_measured(tmp_path: Path) -> None:
    assert _trace(tmp_path, probe_exit=0, probes=[]).blocked() is None


def test_a_strace_that_cannot_trace_is_left_out_and_nothing_is_counted(tmp_path: Path) -> None:
    trace = _trace(tmp_path, probe_exit=1, probes=[])  # ptrace denied: exit 1, runs nothing

    assert trace.command == _COMMAND
    assert trace.blocked() is None


def test_the_log_is_outside_every_writable_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writable = tmp_path / "work"
    (writable / "tmp").mkdir(parents=True)
    monkeypatch.setattr(tempfile, "tempdir", str(writable / "tmp"))  # TMPDIR in the cwd

    trace = _trace(writable, probe_exit=0, probes=[])

    assert not _log(trace.command).resolve().is_relative_to(writable.resolve())
    assert trace.blocked() is None
