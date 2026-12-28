"""Stopping ``nova serve --topology`` leaves no child process behind.

The layout pool was shut down without waiting. uvicorn then re-raises SIGTERM, which
kills the server before the pool has told its worker to exit; the worker (and with
``forkserver``, the fork server and resource tracker) stayed running.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
pytest.importorskip("networkx")

import novafabric  # noqa: E402
from novafabric.serve.topology import layout_pipeline_3d as pipeline_module  # noqa: E402
from novafabric.serve.topology.layout_pipeline_3d import LayoutPipeline3D  # noqa: E402
from novafabric.serve.topology.snapshot_store_3d import SnapshotStore3D  # noqa: E402

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")


def _stat(pid: int) -> tuple[str, int, str] | None:
    """``(state, parent pid, start time)`` of *pid*, or ``None`` once it is gone."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = raw.rsplit(")", 1)[1].split()
    return fields[0], int(fields[1]), fields[19]


def _running(pid: int, started: str) -> bool:
    now = _stat(pid)
    return now is not None and now[2] == started and now[0] not in ("Z", "X")


def _descendants(root: int) -> dict[int, str]:
    """Every process below *root*, as ``{pid: start time}``."""
    table = {int(n): _stat(int(n)) for n in os.listdir("/proc") if n.isdigit()}
    found: dict[int, str] = {}
    parents = [root]
    while parents:
        parent = parents.pop()
        for pid, stat in table.items():
            if stat is not None and stat[1] == parent:
                found[pid] = stat[2]
                parents.append(pid)
    return found


def test_close_returns_only_after_the_worker_has_exited() -> None:
    pipe = LayoutPipeline3D(SnapshotStore3D())
    pid = pipe._executor.submit(os.getpid).result(timeout=60)
    started = _stat(pid)
    assert started is not None

    pipe.close()

    assert not _running(pid, started[2])


def test_close_stops_a_worker_that_is_still_computing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline_module, "_CLOSE_GRACE_S", 0.5)
    pipe = LayoutPipeline3D(SnapshotStore3D())
    pid = pipe._executor.submit(os.getpid).result(timeout=60)
    started = _stat(pid)
    assert started is not None
    pipe._executor.submit(time.sleep, 120)

    t0 = time.monotonic()
    pipe.close()

    assert time.monotonic() - t0 < 30
    assert not _running(pid, started[2])


def test_the_layout_worker_is_not_forked_from_the_server() -> None:
    """A fork of a threaded server can hang on a lock that another thread held.

    ``nova serve --topology`` hung at start this way: the worker was forked while another
    thread was importing ``numpy.random``, and waited for that import for ever.
    """
    pipe = LayoutPipeline3D(SnapshotStore3D())
    try:
        assert pipe._executor.submit(os.getppid).result(timeout=60) != os.getpid()
    finally:
        pipe.close()


@pytest.mark.parametrize("method", ["fork", "forkserver", "spawn"])
def test_sigterm_leaves_no_child_of_serve_topology(tmp_path: Path, method: str) -> None:
    """Whatever the start method: Python 3.14 defaults to ``forkserver`` on Linux, 3.12 to ``fork``."""
    if method not in multiprocessing.get_all_start_methods():
        pytest.skip(f"no {method} start method on this platform")
    capsule = tmp_path / "runs" / "r1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: r1\nexit_code: 0\n")
    # One model call gives the graph an edge, so startup runs a layout in the pool.
    call = {"gen_ai.system": "p", "gen_ai.request.model": "m"}
    (capsule / "model-calls.jsonl").write_text(json.dumps(call) + "\n")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("NOVA")}
    env.update(
        HOME=str(tmp_path / "home"),
        NOVAFABRIC_HOME=str(tmp_path / "home" / ".novafabric"),
        PYTHONPATH=str(Path(novafabric.__file__).parents[1]),
    )
    log = tmp_path / "serve.log"
    children: dict[int, str] = {}
    with log.open("w") as out:
        # The server is started as the CLI is, after choosing the start method the way a
        # Python whose default it is would have.
        argv = ["serve", "--experimental", "--topology", "--no-browser", "--port", str(port),
                "--capsule-dir", str(capsule.parent)]
        launcher = (
            "import multiprocessing, sys; "
            f"multiprocessing.set_start_method({method!r}); "
            f"sys.argv = ['nova', *{argv!r}]; "
            "from novafabric.cli.main import app; app()"
        )
        server = subprocess.Popen(
            [sys.executable, "-c", launcher],
            env=env, cwd=tmp_path, stdout=out, stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + 90
        while True:
            assert server.poll() is None, log.read_text()
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/docs", timeout=2).close()
                break
            except OSError:
                assert time.monotonic() < deadline, log.read_text()
                time.sleep(0.1)
        children = _descendants(server.pid)
        assert children, "the layout worker never started"

        server.send_signal(signal.SIGTERM)
        server.wait(timeout=60)

        # The fork server and resource tracker exit just after the server does.
        deadline = time.monotonic() + 10
        while (left := [p for p, t in children.items() if _running(p, t)]) and (
            time.monotonic() < deadline
        ):
            time.sleep(0.1)
        assert not left, f"still running after SIGTERM: {left}"
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()
        for pid, started in children.items():  # only what this test saw it start
            if _running(pid, started):
                os.kill(pid, signal.SIGKILL)
