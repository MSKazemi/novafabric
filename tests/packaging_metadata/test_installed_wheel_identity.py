"""The identity an installed wheel reports is the identity of that wheel.

The wheel is built here, unpacked into a directory of its own and run from there:

* ``GET /api/version`` names the wheel's release and the commit stamped into it;
* the dashboard it ships names the same release and was built from the current sources;
* neither is the dashboard's internal npm package version.

Its dependencies are those of the test environment; ``publish-pypi.yml`` checks the
dependency side of the file it uploads.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import pytest
from tests.packaging_metadata.test_dashboard_bundle_is_current import (
    DASHBOARD,
    DASHBOARD_RULE,
    _digest,
    _inputs,
    _tracked,
)

REPO = Path(__file__).resolve().parents[2]
COMMIT = "0123456789abcdef0123456789abcdef01234567"

pytestmark = pytest.mark.xdist_group("installed_wheel")

# Runs with the unpacked wheel first on the import path.
PROBE = """
import importlib.metadata, importlib.resources, json, sys
from pathlib import Path

import novafabric
from fastapi.testclient import TestClient
from novafabric.serve.app import create_app

work, token, digest, release = sys.argv[1:]
app = create_app(token=token, capsule_dir=Path(work) / "runs", db_path=Path(work) / "r.db")
with TestClient(app) as client:
    headers = {"host": "127.0.0.1:4321", "Authorization": "Bearer " + token}
    answer = client.get("/api/version", headers=headers).json()
chunks = importlib.resources.files("novafabric") / "serve" / "static" / "_astro"
scripts = [p.read_text(encoding="utf-8") for p in chunks.iterdir() if p.name.endswith(".js")]
print(json.dumps({
    "package_file": novafabric.__file__,
    "metadata_version": importlib.metadata.version("novafabric"),
    "api_version": answer["version"],
    "api_build": [answer["build_sha"], answer["build_sha_source"]],
    "bundle_names_release": any('"%s"' % release in s or "`%s`" % release in s for s in scripts),
    "bundle_names_digest": any(digest in s for s in scripts),
}))
"""


@pytest.fixture(scope="module")
def installed(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is needed to build the wheel")
    work = tmp_path_factory.mktemp("wheel")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVA_", "NOVAFABRIC_"))}
    subprocess.run(
        [uv, "build", "--wheel", "-o", str(work / "dist")],
        cwd=REPO,
        env=env | {"NOVA_BUILD_SHA": COMMIT},
        check=True,
        capture_output=True,
        timeout=300,
    )
    (wheel,) = (work / "dist").glob("novafabric-*.whl")
    site = work / "site"
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(site)
    digest = _digest(DASHBOARD, _tracked(DASHBOARD, _inputs(DASHBOARD_RULE)))
    with (REPO / "pyproject.toml").open("rb") as fh:
        release = tomllib.load(fh)["project"]["version"]
    probe = work / "probe.py"
    probe.write_text(PROBE, encoding="utf-8")
    env |= {"PYTHONPATH": str(site), "HOME": str(work), "NOVAFABRIC_HOME": str(work / "home")}
    done = subprocess.run(
        [sys.executable, str(probe), str(work), "t" * 32, digest, release],
        cwd=work,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr
    seen: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen["package_file"].startswith(str(site)), "the probe did not run the built wheel"
    return seen | {"release": release, "wheel_name": wheel.name}


def test_the_server_of_an_installed_wheel_names_that_wheel(installed: dict[str, Any]) -> None:
    release = installed["release"]
    assert installed["wheel_name"].startswith(f"novafabric-{release}-")
    assert installed["metadata_version"] == release
    assert installed["api_version"] == release
    assert installed["api_build"] == [COMMIT, "stamp"]


def test_the_dashboard_of_an_installed_wheel_names_that_wheel(installed: dict[str, Any]) -> None:
    assert installed["bundle_names_release"], "the shipped dashboard names another release"
    assert installed["bundle_names_digest"], "the shipped dashboard was built from other sources"
    package = json.loads((DASHBOARD / "package.json").read_text(encoding="utf-8"))
    assert installed["api_version"] != package["version"], "the npm version is not the release"
