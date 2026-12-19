"""The CLI, the REST server and the dashboard keep seal proposals in ONE directory.

``nova seal propose`` / ``approve`` / ``verify`` / ``bypass`` write to and read from the
promote bundle store. The ``/v0/seal/*`` server routes and the dashboard's ``/api/seal/*``
routes read the same store. A proposal made on the command line must be the one the server
and the dashboard show, whichever of ``NOVAFABRIC_HOME`` and ``XDG_DATA_HOME`` is set.

Each scenario runs in a fresh Python process with a temporary ``HOME`` and the live
variables removed, and records the base directory every surface hands to
``PromoteBundleStore``. The expected directory is spelled out here, not taken from the code
under test.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

_PROBE = textwrap.dedent(
    """
    import json, sys
    from pathlib import Path

    from novafabric.promote.bundle_store import PromoteBundleStore

    work = Path(sys.argv[1])
    seen = {}
    surface = ["?"]
    real_init = PromoteBundleStore.__init__

    def spy(self, base_dir, *args, **kwargs):
        seen.setdefault(surface[0], str(base_dir))
        real_init(self, base_dir, *args, **kwargs)

    PromoteBundleStore.__init__ = spy

    # 1. the command line: ``nova seal approve`` opens the store before it reads a key
    surface[0] = "cli"
    from typer.testing import CliRunner
    from novafabric.cli.main import app as cli_app

    CliRunner().invoke(cli_app, [
        "seal", "approve", "00000000-0000-0000-0000-000000000000",
        "--capsule-id", "cap-1", "--key", "/nonexistent", "--cert", "/nonexistent",
    ])

    # 2. the REST server
    surface[0] = "server"
    from fastapi.testclient import TestClient
    from novafabric.server.app import create_app as create_server
    from novafabric.server.config import ServerConfig

    server = TestClient(
        create_server(ServerConfig(db_path=str(work / "server.db"), insecure_no_auth=True)),
        raise_server_exceptions=False,
    )
    server.get("/v0/seal/cap-1/proposals")

    # 3. the dashboard
    surface[0] = "dashboard"
    from novafabric.serve.app import create_app as create_dashboard

    (work / "runs").mkdir()
    dash = TestClient(
        create_dashboard(token="t", capsule_dir=work / "runs", db_path=work / "registry.db"),
        raise_server_exceptions=False,
    )
    dash.get(
        "/api/seal/cap-1/proposals",
        headers={"host": "localhost", "Authorization": "Bearer t"},
    )
    print(json.dumps(seen))
    """
)


def _resolved(tmp_path: Path, **env: str) -> dict[str, str]:
    """The directory each surface used, in a clean process with *env* added."""
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    clean = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "NOVAFABRIC_HOME",
            "NOVAFABRIC_CAPSULE_DIR",
            "XDG_DATA_HOME",
            "NOVAFABRIC_SEAL_DB_PATH",
            "NOVAFABRIC_SEAL_CONFIG",
            "NOVA_DATA_DIR",
        }
    }
    # The child must import the tree under test, not an installed copy.
    src = str(Path(__file__).resolve().parents[2] / "src")
    clean["PYTHONPATH"] = src
    clean["HOME"] = str(home)
    clean.update(env)
    done = subprocess.run(
        [sys.executable, "-c", _PROBE, str(work)],
        env=clean,
        cwd=work,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    seen: dict[str, str] = json.loads(done.stdout.strip().splitlines()[-1])
    return seen


def _xdg_abs(tmp_path: Path) -> str:
    return str(tmp_path / "xdg")


def test_with_neither_variable_set_every_surface_uses_the_old_cli_default(tmp_path: Path) -> None:
    seen = _resolved(tmp_path)
    expected = str(tmp_path / "home" / ".local" / "share" / "novafabric")
    assert seen == {"cli": expected, "server": expected, "dashboard": expected}


def test_with_novafabric_home_set_every_surface_uses_it(tmp_path: Path) -> None:
    nova = str(tmp_path / "nova")
    seen = _resolved(tmp_path, NOVAFABRIC_HOME=nova)
    assert seen == {"cli": nova, "server": nova, "dashboard": nova}


def test_with_an_absolute_xdg_data_home_every_surface_follows_it(tmp_path: Path) -> None:
    expected = str(tmp_path / "xdg" / "novafabric")
    seen = _resolved(tmp_path, XDG_DATA_HOME=_xdg_abs(tmp_path))
    assert seen == {"cli": expected, "server": expected, "dashboard": expected}


def test_a_relative_xdg_data_home_is_ignored_by_every_surface(tmp_path: Path) -> None:
    expected = str(tmp_path / "home" / ".local" / "share" / "novafabric")
    seen = _resolved(tmp_path, XDG_DATA_HOME="relative/data")
    assert seen == {"cli": expected, "server": expected, "dashboard": expected}


def test_novafabric_home_wins_over_xdg_data_home_on_every_surface(tmp_path: Path) -> None:
    nova = str(tmp_path / "nova")
    seen = _resolved(tmp_path, NOVAFABRIC_HOME=nova, XDG_DATA_HOME=_xdg_abs(tmp_path))
    assert seen == {"cli": nova, "server": nova, "dashboard": nova}
