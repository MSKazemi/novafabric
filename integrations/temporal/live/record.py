#!/usr/bin/env python3
"""Record the event history of a sample workflow on a real Temporal dev server.

Downloads the Temporal CLI, pinned by SHA-256, and the Python SDK into a work
folder, starts the CLI's development server on loopback, runs ``sample.py`` and
exports its history with ``temporal workflow show --output json``. It writes
``history.json``, the export byte for byte, and ``MANIFEST.json`` to
``recorded`` in the work folder, which it names at the end. It exits 0 only if the
history holds what the sample does.

Run it on a throwaway Linux machine. Standard library only; nothing of it is part
of NovaFabric's package.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CLI_VERSION = "1.11.0"
CLI_SHA256 = {
    "amd64": "aa4f18975ef08c367052549568e06f94038a6c3755c4581fa1556f5eb62fa24f",
    "arm64": "5d95ec183531597b140f330c6b0ad8be711936fec8e83cc0b4334f4a454f7bd3",
}
CLI_URL = (
    "https://github.com/temporalio/cli/releases/download/"
    "v{version}/temporal_cli_{version}_linux_{arch}.tar.gz"
)
SDK_VERSION = "1.38.0"
ARCHITECTURES = {"x86_64": "amd64", "aarch64": "arm64"}
WORKFLOW_ID = "nova-live-order"
START_TIMEOUT_S = 60
# Nobody's own Temporal settings may send the sample to another server.
NO_CONFIG = ["--disable-config-file", "--disable-config-env"]


class RecordError(RuntimeError):
    """The recording failed or does not show what the sample does."""


def _run(argv: list[str], env: dict[str, str], timeout: float = 300) -> bytes:
    done = subprocess.run(argv, env=env, capture_output=True, timeout=timeout, check=False)
    if done.returncode != 0:
        output = (done.stdout + done.stderr).decode("utf-8", "replace")
        raise RecordError(f"{Path(argv[0]).name} exited {done.returncode}:\n{output[-4000:]}")
    return done.stdout


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert isinstance(port, int)
    return port


def install(work: Path, arch: str, env: dict[str, str]) -> tuple[str, str]:
    """The paths of the ``temporal`` binary and of the sample's Python."""
    url = CLI_URL.format(version=CLI_VERSION, arch=arch)
    with urllib.request.urlopen(url, timeout=120) as answer:
        archive = answer.read()
    if hashlib.sha256(archive).hexdigest() != CLI_SHA256[arch]:
        raise RecordError(f"{url} is not the file this script was written for")
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extract("temporal", work, filter="data")
    _run([sys.executable, "-m", "venv", str(work / "venv")], env)
    python = str(work / "venv" / "bin" / "python")
    _run([python, "-m", "pip", "install", "--quiet", "--only-binary", ":all:",
          f"temporalio=={SDK_VERSION}"], env)
    return str(work / "temporal"), python


def wait_until_ready(cli: str, address: str, server: subprocess.Popen[bytes],
                     env: dict[str, str]) -> None:
    deadline = time.monotonic() + START_TIMEOUT_S
    while True:
        if server.poll() is not None:
            raise RecordError(f"the server exited {server.returncode}; see server.log")
        try:
            _run([cli, "operator", "namespace", "describe", "--namespace", "default",
                  "--address", address, *NO_CONFIG], env, timeout=10)
            return
        except (RecordError, subprocess.TimeoutExpired):
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def record(work: Path, cli: str, python: str, env: dict[str, str]) -> bytes:
    """Start the server, run the sample, return the export; the server is stopped."""
    address = f"127.0.0.1:{_free_port()}"
    # A copy, because a failure's stack trace holds the path of the file.
    sample = shutil.copy(HERE / "sample.py", work / "sample.py")
    with (work / "server.log").open("wb") as log:
        server = subprocess.Popen(
            [cli, "server", "start-dev", "--headless", "--ip", "127.0.0.1",
             "--port", address.rpartition(":")[2], *NO_CONFIG],
            env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            wait_until_ready(cli, address, server, env)
            _run([python, str(sample), address, WORKFLOW_ID], env, timeout=120)
            return _run([cli, "workflow", "show", "--workflow-id", WORKFLOW_ID,
                         "--output", "json", "--address", address, *NO_CONFIG], env, timeout=30)
        finally:
            server.terminate()
            try:
                server.wait(timeout=20)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def check(export: bytes) -> dict[str, int]:
    """Refuse a history that is not the sample's, or that names this machine."""
    events: list[dict[str, Any]] = json.loads(export)["events"]
    counts: dict[str, int] = {}
    for event in events:
        counts[event["eventType"]] = counts.get(event["eventType"], 0) + 1
    attempts = [int(event["activityTaskStartedEventAttributes"]["attempt"])
                for event in events if event["eventType"] == "EVENT_TYPE_ACTIVITY_TASK_STARTED"]
    ends = [counts.get(f"EVENT_TYPE_{name}", 0) for name in
            ("ACTIVITY_TASK_COMPLETED", "ACTIVITY_TASK_FAILED", "WORKFLOW_EXECUTION_COMPLETED")]
    if attempts != [2, 1] or ends != [1, 1, 1]:
        raise RecordError(f"not the sample's history: attempts {attempts}, events {counts}")
    found = [what for what, text in
             (("host name", socket.gethostname()), ("home folder", str(Path.home())))
             if text.encode() in export]
    if found:
        raise RecordError(f"the history holds this machine's {' and '.join(found)}; "
                          "use a --work folder outside the home folder")
    return counts


def work_folder(chosen: Path | None) -> Path:
    """A new folder of our own, or *chosen* if nobody else can write to it or replace it.

    Programs are unpacked and run there, so another user must not be able to swap them,
    in the folder or by moving one of its parents.
    """
    if chosen is None:
        # Not $TMPDIR, which may be in the home folder: see `check`.
        return Path(tempfile.mkdtemp(prefix="nova-temporal-live-", dir="/tmp"))
    before = os.umask(0o077)  # new parents too are only ours
    try:
        chosen.mkdir(mode=0o700, parents=True, exist_ok=True)
    finally:
        os.umask(before)
    if chosen.is_symlink():
        raise RecordError(f"{chosen} is a link, not a folder")
    work = chosen.resolve()
    for folder in (work, *work.parents):
        found = folder.stat()
        parent = folder != work
        owners = {os.geteuid(), 0} if parent else {os.geteuid()}
        # In a sticky parent, such as /tmp, only the owner can move or replace an entry.
        sticky = parent and found.st_mode & stat.S_ISVTX
        if found.st_uid not in owners or (
                found.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not sticky):
            raise RecordError(f"{folder} belongs to, or can be written by, another user")
    if any(work.iterdir()):
        raise RecordError(f"{work} is not empty")
    return work


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--work", type=Path,
                        help="new or empty folder for everything this writes; no other user "
                             "may write to it or, unless sticky, to a parent of it "
                             "(default: a new one in /tmp)")
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error("Python 3.12 or later is needed")
    arch = ARCHITECTURES.get(platform.machine())
    if sys.platform != "linux" or arch is None:
        parser.error("Linux on x86_64 or aarch64 is needed")
    try:
        work = work_folder(args.work)
    except (RecordError, OSError) as exc:
        parser.error(f"{exc}; choose another --work")
    (work / "home").mkdir()
    (work / "recorded").mkdir()
    # So that a `kill` also stops the server.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(work / "home"),
           "TEMPORAL_VERSION_CHECK_DISABLED": "1"}

    try:
        cli, python = install(work, arch, env)
        export = record(work, cli, python, env)
        (work / "recorded" / "history.json").write_bytes(export)
        counts = check(export)
        version = _run([cli, "--version"], env).decode().strip()
    except (RecordError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}\neverything is in {work}")
        return 1
    manifest = {
        "producer": {"name": "temporal", "version": version, "license": "MIT",
                     "archive_sha256": f"sha256:{CLI_SHA256[arch]}"},
        "sdk": {"name": "temporalio", "version": SDK_VERSION, "license": "MIT"},
        "recorded_with": "integrations/temporal/live/record.py",
        "sha256": {"history.json": f"sha256:{hashlib.sha256(export).hexdigest()}"},
    }
    (work / "recorded" / "MANIFEST.json").write_text(
        json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"PASS: {sum(counts.values())} events; copy both files of {work / 'recorded'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
