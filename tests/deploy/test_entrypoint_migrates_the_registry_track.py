"""The Docker entrypoint migrates the Alembic tracks each mode needs.

``nova server start`` refuses to start unless the registry track's stamp in
``NOVAFABRIC_POSTGRES_DSN`` is at head (``novafabric.server.schema_skew``). The
entrypoint once ran only the MetadataStore track (``nova db upgrade``'s default)
for both modes; both tracks then kept their stamp in one ``alembic_version``
table, and in the bundled compose stack both DSNs name the same database, so
server mode was stamped ``v005`` and refused with ``SchemaSkewError``.

The MetadataStore track now keeps its own version table, so server mode runs
both tracks: the MetadataStore track first (it moves a stamp an earlier image
left in ``alembic_version``, which the registry track needs gone), then the
registry track at ``NOVA_DB_REVISION``. Dashboard mode keeps the MetadataStore
track only. The script is executed for real with ``nova`` and ``pg_isready``
replaced by recording stubs, and ``/data`` redirected into ``tmp_path`` (the
entrypoint creates its bind-mount directories there).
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


def _run(
    tmp_path: Path, mode: str, *, fail_on: str | None = None, extra_env: dict[str, str] | None = None
) -> tuple[int, list[list[str]]]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "nova-calls.log"
    (bindir / "pg_isready").write_text("#!/bin/sh\nexit 0\n")
    # The stub records each call; it fails the first call whose arguments
    # contain *fail_on*, so the test can check the script stops there.
    fail = f'case "$*" in *"{fail_on}"*) exit 3;; esac\n' if fail_on else ""
    (bindir / "nova").write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\n{fail}exit 0\n')
    for stub in bindir.iterdir():
        stub.chmod(0o755)

    data = tmp_path / "data"
    script = tmp_path / "entrypoint.sh"
    script.write_text(ENTRYPOINT.read_text(encoding="utf-8").replace("/data/", f"{data}/"))

    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path),
        "NOVA_MODE": mode,
        **(extra_env or {}),
    }
    result = subprocess.run(
        ["sh", str(script)], env=env, capture_output=True, text=True, timeout=30
    )
    if fail_on is None:
        assert result.returncode == 0, result.stderr
    return result.returncode, [line.split() for line in log.read_text().splitlines()]


def _upgrades(calls: list[list[str]]) -> list[list[str]]:
    return [c for c in calls if c[:2] == ["db", "upgrade"]]


METADATA_TRACK = ["db", "upgrade", "--backend", "postgres", "--revision", "head"]


def test_server_mode_migrates_the_metadata_track_then_the_registry_track(tmp_path: Path) -> None:
    _, calls = _run(tmp_path, "server")
    upgrades = _upgrades(calls)
    assert upgrades == [
        METADATA_TRACK,
        ["db", "upgrade", "--track", "registry", "--backend", "postgres", "--revision", "head"],
    ], upgrades
    assert calls[-1][:2] == ["server", "start"], calls


def test_server_mode_db_revision_pins_the_registry_track_only(tmp_path: Path) -> None:
    _, calls = _run(tmp_path, "server", extra_env={"NOVA_DB_REVISION": "p0002"})
    assert _upgrades(calls) == [
        METADATA_TRACK,
        ["db", "upgrade", "--track", "registry", "--backend", "postgres", "--revision", "p0002"],
    ]


def test_server_mode_stops_when_the_metadata_track_refuses(tmp_path: Path) -> None:
    """``set -e``: a refused stamp move never reaches the registry track or the server."""
    code, calls = _run(tmp_path, "server", fail_on="--backend postgres --revision head")
    assert code != 0
    assert _upgrades(calls) == [METADATA_TRACK], calls
    assert not any(c[:2] == ["server", "start"] for c in calls)


def test_dashboard_mode_keeps_the_metadata_track(tmp_path: Path) -> None:
    _, calls = _run(tmp_path, "dashboard")
    upgrades = _upgrades(calls)
    assert upgrades == [METADATA_TRACK], upgrades
    assert "--track" not in upgrades[0]
    assert calls[-1][0] == "serve", calls
