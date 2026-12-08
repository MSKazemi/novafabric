"""``deploy/hpc/epilog.sh``: what the Slurm epilog really does at job end.

It used to run ``nats stream flush``, a subcommand the nats CLI does not have
(natscli 0.5.1: ``error: expected command but got "flush"``), so the promised
bounded drain never happened. It now sends one JetStream API request for the
per-job stream's info, capped by the wall clock, writes the answer to
``epilog.log`` and says plainly that it drains nothing.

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
from pathlib import Path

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
    spool = tmp_path / "spool"
    (spool / "4242").mkdir(parents=True)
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
        "NOVAFABRIC_SPOOL_BASE": str(node["spool"]),
        "NATS_ARGV_LOG": str(node["argv"]),
        **env,
    }
    return subprocess.run([*shell, str(EPILOG)], env=full_env, capture_output=True,
                          text=True, timeout=60, check=False)


def _log(node: dict[str, Path], job: str = "4242") -> str:
    return (node["spool"] / job / "epilog.log").read_text()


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
    result = _run(node, shell)
    assert result.returncode == 0
    assert not node["argv"].exists()  # the failed redirection stops nats from starting
    assert "epilog.log" not in result.stderr  # log() keeps its own failure quiet


def test_it_still_stops_the_leaf_process_from_the_pid_file(
    node: dict[str, Path], shell: list[str],
) -> None:
    # Start the leaf through a shell that exits at once, so it is not this
    # process's child: a child left unreaped would answer `kill -0` as a zombie.
    leaf_pid = int(subprocess.run(["sh", "-c", "sleep 60 >/dev/null 2>&1 & echo $!"],
                                  capture_output=True, text=True, check=True).stdout)
    pid_file = node["spool"] / "4242" / "hpc-hub.pid"
    pid_file.write_text(str(leaf_pid))
    try:
        started = time.monotonic()
        assert _run(node, shell).returncode == 0
        assert time.monotonic() - started < 4  # SIGTERM worked; no 5 s wait
        with pytest.raises(ProcessLookupError):
            os.kill(leaf_pid, 0)
        assert not pid_file.exists()
    finally:
        try:
            os.kill(leaf_pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
