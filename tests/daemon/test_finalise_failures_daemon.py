"""A warm-daemon capture that hits a full disk ends like a direct ``nova capture``."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

SECRET = "sk-ant-api03-" + "Q" * 93  # an Anthropic-key shape the built-in scanner redacts
# A real daemon whose forked worker cannot write the first file after the workload.
DAEMON = """
import errno, sys
from pathlib import Path
from novafabric.capture.capsule import CapsuleWriter
from novafabric.daemon.server import CaptureDaemon
def full(self, *a, **k):
    raise OSError(errno.ENOSPC, "No space left on device")
CapsuleWriter.write_text = full
daemon = CaptureDaemon(Path(sys.argv[1]))
daemon.bind()
daemon.serve_forever()
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the daemon is Linux only")
def test_full_disk_keeps_the_status_and_leaves_no_raw_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "nf"
    # A short path: an AF_UNIX socket name has about 100 bytes.
    with tempfile.TemporaryDirectory(prefix="nfd") as run_dir:
        sock = Path(run_dir) / "c.sock"
        monkeypatch.setenv("NOVAFABRIC_HOME", str(store))
        monkeypatch.setenv("NOVAFABRIC_CAPTURE_SOCKET", str(sock))
        monkeypatch.setenv("KEY", SECRET)
        daemon = subprocess.Popen([sys.executable, "-c", DAEMON, str(sock)], cwd=tmp_path)
        try:
            deadline = time.monotonic() + 30
            while not sock.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            done = subprocess.run(
                [sys.executable, "-m", "novafabric.daemon.client", "sh", "-c",
                 'printf %s "$KEY" >> "$NOVAFABRIC_CAPSULE_DIR/model-calls.jsonl"; exit 7'],
                cwd=tmp_path, capture_output=True, text=True, timeout=60,
            )
        finally:
            daemon.terminate()
            daemon.wait(timeout=30)

    assert done.returncode == 7, done.stderr
    assert "closed the connection" not in done.stderr
    (stream,) = store.rglob("model-calls.jsonl")
    assert SECRET not in stream.read_text()
    assert (stream.parent / "recovered.json").exists()


# A kill delay of 0.5 s and a finalisation that takes 3 s.
SLOW_DAEMON = """
import sys, time
from pathlib import Path
from novafabric.capture.capsule import CapsuleWriter
from novafabric.daemon import worker
from novafabric.daemon.server import CaptureDaemon
worker._GRACE_KILL_S = 0.5
write_text = CapsuleWriter.write_text
def slow(self, *a, **k):
    marker = Path(sys.argv[2])
    if not marker.exists():
        marker.touch()
        time.sleep(3)
    return write_text(self, *a, **k)
CapsuleWriter.write_text = slow
daemon = CaptureDaemon(Path(sys.argv[1]))
daemon.bind()
daemon.serve_forever()
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the daemon is Linux only")
def test_one_sigterm_does_not_kill_a_slow_finalisation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, marker = tmp_path / "nf", tmp_path / "finalising"
    with tempfile.TemporaryDirectory(prefix="nfd") as run_dir:
        sock = Path(run_dir) / "c.sock"
        monkeypatch.setenv("NOVAFABRIC_HOME", str(store))
        monkeypatch.setenv("NOVAFABRIC_CAPTURE_SOCKET", str(sock))
        monkeypatch.setenv("KEY", SECRET)
        daemon = subprocess.Popen(
            [sys.executable, "-c", SLOW_DAEMON, str(sock), str(marker)], cwd=tmp_path
        )
        try:
            deadline = time.monotonic() + 30
            while not sock.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            client = subprocess.Popen(
                [sys.executable, "-m", "novafabric.daemon.client", "sh", "-c",
                 'printf %s "$KEY"; exit 7'],
                cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            )
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            client.terminate()  # novacap forwards it as one signal frame
            _, stderr = client.communicate(timeout=60)
        finally:
            daemon.terminate()
            daemon.wait(timeout=30)

    assert client.returncode == 7, stderr
    (stdout,) = store.rglob("outputs/stdout.txt")
    assert SECRET not in stdout.read_text()
    assert (stdout.parent.parent / "capsule.yaml").exists()
