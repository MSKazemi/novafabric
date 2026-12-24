"""``deploy/hpc/epilog.sh``: what the Slurm epilog really does at job end.

It used to run ``nats stream flush``, a subcommand the nats CLI does not have
(natscli 0.5.1: ``error: expected command but got "flush"``), so the promised
bounded drain never happened. It now sends one JetStream API request for the
per-job stream's info, capped by the wall clock, writes the answer to
``epilog.log``. Before the leaf stops it also runs a bounded spool drain.

The fake ``nats`` below behaves like natscli 0.5.1 for what the epilog uses,
checked against ``natsio/nats-box`` and a ``nats -js`` server: unknown
subcommands and flags fail; ``request --raw`` prints the API's answer and exits 0
even for "stream not found"; a server it cannot reach exits 1.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import _fake_logger
import pytest

REPO = Path(__file__).resolve().parents[2]
EPILOG = REPO / "deploy" / "hpc" / "epilog.sh"

FAKE_NATS = r"""#!/bin/sh
printf '%s\n' "$*" >> "$NATS_ARGV_LOG"
if [ "$1" = "stream" ] && [ "$2" = "flush" ]; then
  echo 'error: expected command but got "flush", use --help for full help' >&2
  exit 1
fi
[ "$1" = "request" ] || { echo "error: unexpected $1" >&2; exit 1; }
shift
subject=""; body_seen=""
for arg in "$@"; do
  case "$arg" in
    --raw|--timeout=*s) ;;
    --*) echo "error: unknown long flag '$arg'" >&2; exit 1 ;;
    *) if [ -z "$subject" ]; then subject="$arg"; else body_seen=1; fi ;;
  esac
done
[ -n "$body_seen" ] || { echo "error: required argument 'payload' not provided" >&2; exit 1; }
if [ -n "$FAKE_NATS_HANG" ]; then sleep 30; fi
if [ -n "$FAKE_NATS_FAIL" ]; then
  echo "nats: error: nats: no servers available for connection" >&2
  exit 1
fi
if [ "$subject" = '$JS.API.STREAM.INFO.novafabric-4242' ]; then
  echo '{"type":"io.nats.jetstream.api.v1.stream_info_response","config":{"name":"novafabric-4242"},"state":{"messages":3,"bytes":120,"last_seq":3}}'
else
  echo '{"type":"io.nats.jetstream.api.v1.stream_info_response","error":{"code":404,"err_code":10059,"description":"stream not found"}}'
fi
"""


def _shells() -> list[str]:
    found = ["sh"]
    for name in ("dash", "busybox"):
        if shutil.which(name):
            found.append(name)
    return found


@pytest.fixture(params=_shells())
def shell(request: pytest.FixtureRequest) -> list[str]:
    return ["busybox", "sh"] if request.param == "busybox" else [request.param]


@pytest.fixture
def node(tmp_path: Path) -> dict[str, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    nats = bin_dir / "nats"
    nats.write_text(FAKE_NATS)
    nats.chmod(0o755)
    _fake_logger.install(bin_dir)
    spool = tmp_path / "spool"
    (spool / "4242").mkdir(parents=True)
    spool.chmod(0o755)
    return {"bin": bin_dir, "spool": spool, "argv": tmp_path / "nats-argv.log"}


def _run(
    node: dict[str, Path], shell: list[str], *, with_nats: bool = True, job: str = "4242",
    **env: str,
) -> subprocess.CompletedProcess[str]:
    if not with_nats:
        (node["bin"] / "nats").unlink()
    full_env = {
        "PATH": f"{node['bin']}:/usr/bin:/bin",
        "SLURM_JOB_ID": job,
        "SLURM_JOB_UID": str(os.getuid()),
        "NOVAFABRIC_SPOOL_BASE": str(node["spool"]),
        "NATS_ARGV_LOG": str(node["argv"]),
        "NOVAFABRIC_ENV_FILE": "/none",
        **env,
    }
    if shell[0] == "busybox":  # runs its own logger, whatever PATH says
        settings = node["bin"] / "env"
        settings.write_text(
            f'SYSLOG="timeout -k 1 2 {node["bin"]}/logger -t novafabric -p daemon.warning --"\n'
        )
        full_env["NOVAFABRIC_ENV_FILE"] = str(settings)
    return subprocess.run([*shell, str(EPILOG)], env=full_env, capture_output=True,
                          text=True, timeout=60, check=False)


def _log(node: dict[str, Path], job: str = "4242") -> str:
    return (node["spool"] / f"{job}.epilog.log").read_text()


def test_it_never_calls_the_flush_subcommand_the_nats_cli_does_not_have(
    node: dict[str, Path], shell: list[str],
) -> None:
    assert _run(node, shell).returncode == 0
    calls = node["argv"].read_text().splitlines()
    assert calls, "the epilog did not run nats at all"
    assert not any(call.split()[:2] == ["stream", "flush"] for call in calls)
    assert "error:" not in _log(node)


def test_it_sends_one_stream_info_request_with_the_timeout(
    node: dict[str, Path], shell: list[str],
) -> None:
    assert _run(node, shell, NOVAFABRIC_EPILOG_FLUSH_TIMEOUT="7").returncode == 0
    (call,) = node["argv"].read_text().splitlines()
    assert call == "request --raw $JS.API.STREAM.INFO.novafabric-4242  --timeout=7s"
    log = _log(node)
    assert '"messages":3' in log
    assert "no drain" in log


def test_the_default_timeout_is_50_seconds(node: dict[str, Path], shell: list[str]) -> None:
    _run(node, shell)
    assert node["argv"].read_text().rstrip().endswith("--timeout=50s")


def test_the_usual_answer_is_jetstreams_stream_not_found(
    node: dict[str, Path], shell: list[str],
) -> None:
    (node["spool"] / "77").mkdir()
    assert _run(node, shell, job="77").returncode == 0
    log = _log(node, "77")
    assert '"description":"stream not found"' in log
    assert "failed" not in log  # an API answer, not a failed request


def test_an_unreachable_server_is_logged_with_its_exit_code(
    node: dict[str, Path], shell: list[str],
) -> None:
    assert _run(node, shell, FAKE_NATS_FAIL="1").returncode == 0
    log = _log(node)
    assert "no servers available" in log
    assert "failed: exit 1" in log


def test_the_request_is_capped_by_the_wall_clock(node: dict[str, Path], shell: list[str]) -> None:
    started = time.monotonic()
    result = _run(node, shell, FAKE_NATS_HANG="1", NOVAFABRIC_EPILOG_FLUSH_TIMEOUT="1")
    assert result.returncode == 0
    assert time.monotonic() - started < 10  # the fake sleeps 30 s
    assert "gave up after 1 s" in _log(node)


def test_without_the_nats_cli_it_logs_the_skip_and_exits_0(
    node: dict[str, Path], shell: list[str],
) -> None:
    assert _run(node, shell, with_nats=False).returncode == 0
    assert "nats CLI not found" in _log(node)


def test_a_missing_spool_directory_never_fails_the_node(
    node: dict[str, Path], shell: list[str],
) -> None:
    shutil.rmtree(node["spool"] / "4242")
    # Not 4242: this machine may have a spool of that name in the old base, /tmp/novafabric,
    # which the epilog would name.
    result = _run(node, shell, job="42424242")
    assert result.returncode == 0
    assert not node["argv"].exists()  # the prolog made no spool: there is nothing to record
    assert list(node["spool"].iterdir()) == []
    assert result.stderr == ""


def _sleeper(argv0: str) -> subprocess.Popen[bytes]:
    """A `sleep 60` whose argv[0] is *argv0* (what the epilog reads from /proc)."""
    sleep = shutil.which("sleep")
    assert sleep is not None
    return subprocess.Popen([argv0, "60"], executable=sleep,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@pytest.fixture
def processes() -> Iterator[list[subprocess.Popen[bytes]]]:
    started: list[subprocess.Popen[bytes]] = []
    yield started
    for proc in started:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)


def test_it_still_stops_the_leaf_process_from_the_pid_file(
    node: dict[str, Path], shell: list[str], processes: list[subprocess.Popen[bytes]],
) -> None:
    leaf = _sleeper("novafabric-hpc-hub")
    processes.append(leaf)
    pid_file = node["spool"] / "4242.hub.pid"
    pid_file.write_text(f"{leaf.pid}\n")
    started = time.monotonic()
    assert _run(node, shell).returncode == 0
    assert time.monotonic() - started < 4  # SIGTERM worked; no 5 s wait
    assert leaf.wait(timeout=5) == -signal.SIGTERM
    assert not pid_file.exists()


def test_a_pid_that_is_no_longer_the_hub_is_not_signalled(
    node: dict[str, Path], shell: list[str], processes: list[subprocess.Popen[bytes]],
) -> None:
    # The hub exited long ago (it is future design and exits at once) and its PID
    # now belongs to some other process: root must not kill that process.
    other = _sleeper("sleep")
    processes.append(other)
    pid_file = node["spool"] / "4242.hub.pid"
    pid_file.write_text(str(other.pid))
    assert _run(node, shell).returncode == 0
    assert other.poll() is None
    assert not pid_file.exists()
    assert f"pid {other.pid} in 4242.hub.pid is not novafabric-hpc-hub" in _log(node)


def test_a_pid_file_that_is_not_a_plain_pid_is_dropped(
    node: dict[str, Path], shell: list[str],
) -> None:
    pid_file = node["spool"] / "4242.hub.pid"
    pid_file.write_text("1 2\n")
    assert _run(node, shell).returncode == 0
    assert not pid_file.exists()


def test_a_symlinked_spool_directory_is_not_used(
    node: dict[str, Path], shell: list[str], tmp_path: Path,
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    fwd_log = _forwarder(node)
    shutil.rmtree(node["spool"] / "4242")
    (node["spool"] / "4242").symlink_to(elsewhere)
    assert _run(node, shell, FWD_ARGV_LOG=str(fwd_log)).returncode == 0
    assert list(elsewhere.iterdir()) == []
    assert not fwd_log.exists()
    assert not node["argv"].exists()


def test_a_base_that_others_can_write_to_is_not_used(
    node: dict[str, Path], shell: list[str], processes: list[subprocess.Popen[bytes]],
) -> None:
    # Any user could have made the job's directory, or the PID file, there.
    leaf = _sleeper("novafabric-hpc-hub")
    processes.append(leaf)
    (node["spool"] / "4242.hub.pid").write_text(str(leaf.pid))
    node["spool"].chmod(0o1777)
    fwd_log = _forwarder(node)
    result = _run(node, shell, FWD_ARGV_LOG=str(fwd_log))
    assert result.returncode == 0
    for told in (result.stderr, (node["bin"] / "syslog").read_text()):
        assert "other users can write to it; the spool of job 4242 was not drained" in told
    assert leaf.poll() is None
    assert not fwd_log.exists()
    assert not (node["spool"] / "4242.epilog.log").exists()


def test_links_and_a_pid_file_in_the_jobs_directory_are_not_followed(
    node: dict[str, Path], shell: list[str], processes: list[subprocess.Popen[bytes]],
    tmp_path: Path,
) -> None:
    # The names an older epilog wrote, read and removed as root.
    victim = tmp_path / "victim"
    victim.write_text("untouched\n")
    leaf = _sleeper("novafabric-hpc-hub")
    processes.append(leaf)
    (node["spool"] / "4242" / "epilog.log").symlink_to(victim)
    (node["spool"] / "4242" / "hpc-hub.pid").write_text(str(leaf.pid))
    assert _run(node, shell).returncode == 0
    assert victim.read_text() == "untouched\n"
    assert leaf.poll() is None
    assert (node["spool"] / "4242" / "hpc-hub.pid").exists()


@pytest.mark.skipif(os.getuid() == 0, reason="for a slurmd that does not run as root")
def test_the_spool_of_another_user_is_kept(node: dict[str, Path], shell: list[str]) -> None:
    fwd_log = _forwarder(node)
    result = _run(node, shell, FWD_ARGV_LOG=str(fwd_log), SLURM_JOB_UID=str(os.getuid() + 1))
    assert result.returncode == 0
    assert "not to the job's user" in _log(node)
    assert not fwd_log.exists()


FAKE_FORWARDER = r"""#!/bin/sh
printf '%s\n' "$*" >> "$FWD_ARGV_LOG"
exit "${FAKE_FWD_RC:-0}"
"""


def _forwarder(node: dict[str, Path]) -> Path:
    """Install a fake novafabric-spool-forwarder that records its arguments and exits FAKE_FWD_RC."""
    fwd = node["bin"] / "novafabric-spool-forwarder"
    fwd.write_text(FAKE_FORWARDER)
    fwd.chmod(0o755)
    return node["argv"].with_name("fwd-argv.log")


def test_the_drain_runs_the_forwarder_on_the_job_spool_with_its_limits(
    node: dict[str, Path], shell: list[str]
) -> None:
    fwd_log = _forwarder(node)
    assert _run(node, shell, FWD_ARGV_LOG=str(fwd_log)).returncode == 0
    assert fwd_log.read_text().strip() == (
        f"--spool {node['spool'] / '4242'} --drain-until-empty --max-passes 100 --drain-timeout 40s"
    )
    assert "spool " in _log(node) and "drained" in _log(node)
    assert (node["spool"] / "4242").is_dir()  # the epilog never deletes the spool


def test_the_forwarder_gets_the_usual_stack_limit(node: dict[str, Path], shell: list[str]) -> None:
    fwd = node["bin"] / "novafabric-spool-forwarder"
    fwd.write_text('#!/bin/sh\necho "stack $(ulimit -s)"\n')
    fwd.chmod(0o755)
    larger = ["sh", "-c", 'ulimit -S -s 65536 && exec "$@"', "sh", *shell]
    assert _run(node, larger).returncode == 0
    assert "stack 8192\n" in _log(node)


@pytest.mark.parametrize("name", ["1.7.ab.jsonl.staged", "1.7.jsonl.tmp", "checkpoint.json.tmp"])
def test_an_uncommitted_event_is_named_though_the_forwarder_reports_success(
    node: dict[str, Path], shell: list[str], name: str
) -> None:
    fwd_log = _forwarder(node)  # exits 0, as forwarders up to v0.123.0 do
    (node["spool"] / "4242" / name).write_text("event")
    assert _run(node, shell, FWD_ARGV_LOG=str(fwd_log)).returncode == 0
    assert ("can be unsent events" in _log(node)) == (".jsonl." in name)
    assert (node["spool"] / "4242" / name).read_text() == "event"


def test_a_log_that_cannot_be_opened_does_not_stop_the_drain(
    node: dict[str, Path], shell: list[str],
) -> None:
    # As on a disk without a free inode, where every job's log fails.
    (node["spool"] / "4242.epilog.log").mkdir()
    fwd_log = _forwarder(node)
    result = _run(node, shell, FWD_ARGV_LOG=str(fwd_log), FAKE_FWD_RC="3")
    assert result.returncode == 0
    assert "--drain-until-empty" in fwd_log.read_text()
    for told in (result.stderr, (node["bin"] / "syslog").read_text()):
        assert f"{node['spool']}/4242.epilog.log cannot be written" in told
        assert f"job 4242: spool {node['spool']}/4242 not empty after the drain limits" in told


def test_the_outcome_of_a_drain_is_in_the_log_and_not_in_syslog(
    node: dict[str, Path], shell: list[str],
) -> None:
    result = _run(node, shell, FWD_ARGV_LOG=str(_forwarder(node)))
    assert "drained" in _log(node)
    assert not any("4242.epilog.log" in line or "drained" in line and "old base" not in line
                   for line in result.stderr.splitlines())


def test_a_drain_stopped_at_its_limit_keeps_the_spool(node: dict[str, Path], shell: list[str]) -> None:
    fwd_log = _forwarder(node)
    result = _run(node, shell, FWD_ARGV_LOG=str(fwd_log), FAKE_FWD_RC="3")
    assert result.returncode == 0  # the node is never failed
    assert "not empty after the drain limits" in _log(node)
    assert (node["spool"] / "4242").is_dir()


def test_a_failed_drain_is_logged_and_keeps_the_spool(node: dict[str, Path], shell: list[str]) -> None:
    fwd_log = _forwarder(node)
    result = _run(node, shell, FWD_ARGV_LOG=str(fwd_log), FAKE_FWD_RC="1")
    assert result.returncode == 0
    assert "spool drain failed: exit 1" in _log(node)
    assert (node["spool"] / "4242").is_dir()
    for told in (result.stderr, (node["bin"] / "syslog").read_text()):  # nobody reads every log
        assert told.count("spool drain failed: exit 1") == 1
        assert f"(see {node['spool']}/4242.epilog.log)" in told


def test_a_failed_drain_without_a_log_is_named_once(node: dict[str, Path], shell: list[str]) -> None:
    (node["spool"] / "4242.epilog.log").mkdir()
    result = _run(node, shell, FWD_ARGV_LOG=str(_forwarder(node)), FAKE_FWD_RC="1")
    assert result.returncode == 0
    for told in (result.stderr, (node["bin"] / "syslog").read_text()):
        assert told.count("spool drain failed: exit 1") == 1


def test_a_spool_another_forwarder_drains_is_kept_and_named(
    node: dict[str, Path], shell: list[str]
) -> None:
    fwd_log = _forwarder(node)
    result = _run(node, shell, FWD_ARGV_LOG=str(fwd_log), FAKE_FWD_RC="4")
    assert result.returncode == 0
    assert "another forwarder is draining spool" in _log(node)
    assert "failed" not in _log(node)


def test_without_the_forwarder_the_drain_is_skipped_and_logged(
    node: dict[str, Path], shell: list[str]
) -> None:
    assert _run(node, shell).returncode == 0
    assert "was not drained (kept)" in _log(node)


def test_a_hung_drain_is_killed_by_the_wall_clock_and_keeps_the_spool(
    node: dict[str, Path], shell: list[str]
) -> None:
    fwd = node["bin"] / "novafabric-spool-forwarder"
    fwd.write_text("#!/bin/sh\nexec sleep 30\n")  # ignores its own --drain-timeout
    fwd.chmod(0o755)
    started = time.monotonic()
    result = _run(node, shell, NOVAFABRIC_EPILOG_DRAIN_TIMEOUT="1")
    assert result.returncode == 0
    assert time.monotonic() - started < 20  # killed at the drain timeout + 10 s
    assert "spool drain gave up after 1 s" in _log(node)
    assert (node["spool"] / "4242").is_dir()


@pytest.mark.parametrize("value", ["40s", "0.5", "08", "0", "-1", "a b"])
def test_a_drain_timeout_that_is_not_a_number_never_fails_the_node(
    node: dict[str, Path], shell: list[str], value: str
) -> None:
    # "40s" in shell arithmetic ended the epilog with status 1 or 2 before the drain.
    fwd_log = _forwarder(node)
    result = _run(node, shell, FWD_ARGV_LOG=str(fwd_log), NOVAFABRIC_EPILOG_DRAIN_TIMEOUT=value)
    assert result.returncode == 0
    assert fwd_log.read_text().strip().endswith("--drain-timeout 40s")
    assert "is not a whole number of seconds; using 40" in _log(node)


def test_a_valid_drain_timeout_is_passed_on(node: dict[str, Path], shell: list[str]) -> None:
    fwd_log = _forwarder(node)
    _run(node, shell, FWD_ARGV_LOG=str(fwd_log), NOVAFABRIC_EPILOG_DRAIN_TIMEOUT="120")
    assert fwd_log.read_text().strip().endswith("--drain-timeout 120s")
    assert "using 40" not in _log(node)
