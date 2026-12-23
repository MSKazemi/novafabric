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
