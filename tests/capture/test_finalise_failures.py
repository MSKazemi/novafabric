"""A full disk or a signal while the capsule is written: no raw stream left unannounced."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from novafabric.capture.recover import recover_capsules

SECRET = "sk-ant-api03-" + "Q" * 93  # an Anthropic-key shape the built-in scanner redacts
WORKLOAD = (
    'printf \'%s\' "$KEY" >> "$NOVAFABRIC_CAPSULE_DIR/model-calls.jsonl"; echo "$KEY"; exit 7'
)
# Injects the failure inside a real ``nova capture`` process.
DRIVER = """
import errno, os, signal, sys
from novafabric.capture import secrets
from novafabric.capture.capsule import CapsuleWriter
mode = sys.argv.pop(1)
if mode.startswith("enospc"):
    def full(self, *a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")
    CapsuleWriter.write_text = full          # the first write after the workload
    if mode == "enospc-no-redaction":        # no room for the redacted copies either
        secrets.replace_capsule_file = full
else:
    real = secrets.SecretScannerV0.scan_and_redact
    def interrupted(self):
        for _ in range(2 if mode == "sigterm-twice" else 1):
            os.kill(os.getpid(), signal.SIGTERM)
        return real(self)
    secrets.SecretScannerV0.scan_and_redact = interrupted
from novafabric.cli.main import app
app()
"""

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX signals")


def _capture(tmp_path: Path, mode: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    done = subprocess.run(
        [sys.executable, "-c", DRIVER, mode, "capture", "--no-daemon", "-o",
         str(tmp_path / "runs"), "--", "sh", "-c", WORKLOAD],
        cwd=tmp_path, env={**os.environ, "KEY": SECRET},
        capture_output=True, text=True, timeout=120,
    )
    (capsule_dir,) = [p for p in (tmp_path / "runs").iterdir() if p.is_dir()]
    return done, capsule_dir


def _raw_files(capsule_dir: Path) -> list[str]:
    return [p.name for p in capsule_dir.rglob("*")
            if p.is_file() and SECRET.encode() in p.read_bytes()]


@posix
def test_full_disk_redacts_the_streams_and_keeps_the_exit_status(tmp_path: Path) -> None:
    done, capsule_dir = _capture(tmp_path, "enospc")

    assert done.returncode == 7, done.stderr
    assert _raw_files(capsule_dir) == []
    assert (capsule_dir / "recovered.json").exists()
    assert not (capsule_dir / "capsule.yaml").exists()  # still reads as incomplete


@posix
def test_full_disk_that_blocks_redaction_says_how_to_recover(tmp_path: Path) -> None:
    done, capsule_dir = _capture(tmp_path, "enospc-no-redaction")

    assert done.returncode == 7, done.stderr
    assert "NOT redacted" in done.stderr
    assert "nova doctor --recover" in done.stderr
    assert capsule_dir.stat().st_mode & 0o077 == 0
    assert not (capsule_dir / "recovered.json").exists()
    (outcome,) = recover_capsules(tmp_path / "runs")
    assert outcome.status == "recovered"
    assert _raw_files(capsule_dir) == []


@posix
def test_sigterm_while_finalising_finishes_the_capsule(tmp_path: Path) -> None:
    done, capsule_dir = _capture(tmp_path, "sigterm")

    assert done.returncode == 7, done.stderr
    assert _raw_files(capsule_dir) == []
    manifest = yaml.safe_load((capsule_dir / "capsule.yaml").read_text())
    assert manifest["status"] == "failure"
    assert "capture_incomplete" not in manifest.get("metadata", {})


@posix
def test_second_sigterm_ends_at_once_and_the_run_is_recoverable(tmp_path: Path) -> None:
    done, capsule_dir = _capture(tmp_path, "sigterm-twice")

    assert done.returncode == -15, done.stderr
    assert not (capsule_dir / "capsule.yaml").exists()
    assert capsule_dir.stat().st_mode & 0o077 == 0
