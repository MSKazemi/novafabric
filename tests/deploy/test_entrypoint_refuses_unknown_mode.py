"""The Docker entrypoint refuses an unknown NOVA_MODE instead of starting the dashboard.

Any value other than ``server`` used to fall through to dashboard mode, so a typo
(``NOVA_MODE=Server``, ``sever``, ``api``) started ``nova serve --insecure``, the
experimental dashboard with irreversible operations, where the operator had asked
for the authenticated API server. The script is executed for real with ``nova``
and ``pg_isready`` replaced by recording stubs, and ``/data`` redirected into
``tmp_path``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ENTRYPOINT = REPO / "deploy" / "docker" / "entrypoint.sh"

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")


def _run(tmp_path: Path, mode: str | None) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    log.write_text("")
    for name in ("nova", "pg_isready"):
        stub = bindir / name
        stub.write_text(f'#!/bin/sh\nprintf "{name} %s\\n" "$*" >> "{log}"\nexit 0\n')
        stub.chmod(0o755)

    data = tmp_path / "data"
    script = tmp_path / "entrypoint.sh"
    script.write_text(ENTRYPOINT.read_text(encoding="utf-8").replace("/data/", f"{data}/"))

    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path),
    }
    if mode is not None:
        env["NOVA_MODE"] = mode
    result = subprocess.run(
        ["sh", str(script)], env=env, capture_output=True, text=True, timeout=30
    )
    return result, log.read_text().splitlines()


@pytest.mark.parametrize("mode", ["Server", "sever", "api", "SERVER", "dashboard ", "server;"])
def test_an_unknown_mode_is_refused_before_anything_runs(tmp_path: Path, mode: str) -> None:
    result, calls = _run(tmp_path, mode)
    assert result.returncode == 2, (result.returncode, result.stderr)
    assert "unknown NOVA_MODE" in result.stderr
    assert f"'{mode}'" in result.stderr
    assert "'dashboard' or 'server'" in result.stderr
    # Neither the Postgres wait nor any nova command (migration, serve, server) ran.
    assert calls == [], calls


@pytest.mark.parametrize(
    ("mode", "process"),
    [
        ("server", ["nova", "server", "start"]),
        ("dashboard", ["nova", "serve"]),
        (None, ["nova", "serve"]),
        ("", ["nova", "serve"]),
    ],
)
def test_the_known_modes_and_the_default_still_start(
    tmp_path: Path, mode: str | None, process: list[str]
) -> None:
    result, calls = _run(tmp_path, mode)
    assert result.returncode == 0, result.stderr
    assert calls[0].startswith("pg_isready"), calls
    # Compare whole tokens: "nova server start" also starts with "nova serve".
    assert calls[-1].split()[: len(process)] == process, calls
