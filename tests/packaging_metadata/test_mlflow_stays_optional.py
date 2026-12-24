"""A default install neither requires nor imports ``mlflow``.

A stand-in ``mlflow`` package on ``PYTHONPATH`` leaves a mark when any process imports it,
the captured workload included, and then fails like a missing one.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

STAND_IN = """\
import os
with open(os.environ["MLFLOW_IMPORT_MARK"], "a") as mark:
    mark.write("imported\\n")
raise ImportError("No module named 'mlflow'")
"""

LOCAL_WORK = """\
import importlib, pathlib, pkgutil, sys

import novafabric.adapters.mlflow
import novafabric.interop
from novafabric.adapters.mlflow import lookup_run
from novafabric.cli.main import app
from novafabric.interop.mlflow_link import link_run
from novafabric.interop.mlflow_otlp import export_to_mlflow
from novafabric.interop.mlflow_sync import publish_run

names = [m.name for m in pkgutil.iter_modules(novafabric.interop.__path__) if "mlflow" in m.name]
assert len(names) >= 9, names
for name in names:
    importlib.import_module(f"novafabric.interop.{name}")

def nova(*args):
    try:
        app(list(args))
    except SystemExit as done:
        assert not done.code, (args, done.code)

runs = pathlib.Path(sys.argv[1])
nova("capture", "--output-dir", str(runs), "--", sys.executable, "-c", "print('hello')")
(manifest,) = runs.glob("*/capsule.yaml")
nova("validate", str(manifest.parent))

assert lookup_run("abc123").status == "not_checked"
assert link_run(manifest.parent, "abc123").status == "local_only"
assert publish_run(manifest.parent, experiment_id="1").status == "local_only"
sent = export_to_mlflow(manifest.parent, "http://127.0.0.1:1/v1/traces", experiment_id="1")
assert sent.status == "unreachable", sent
"""


def _run(tmp_path: Path, script: str, *args: str) -> tuple[subprocess.CompletedProcess[str], bool]:
    package = tmp_path / "path" / "mlflow"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(STAND_IN, encoding="utf-8")
    mark, home = tmp_path / "mark", tmp_path / "home"
    home.mkdir()
    done = subprocess.run(
        [sys.executable, "-c", script, *args],
        env={
            "PATH": os.environ["PATH"],
            "PYTHONPATH": f"{package.parent}{os.pathsep}{REPO / 'src'}",
            "HOME": str(home),
            "NOVAFABRIC_HOME": str(home / "nova"),
            "MLFLOW_IMPORT_MARK": str(mark),
            # Set in many MLflow shops; it must not start a lookup.
            "MLFLOW_TRACKING_URI": "http://127.0.0.1:1",
        },
        cwd=tmp_path, capture_output=True, text=True, timeout=300, check=False,
    )
    return done, mark.exists()


def test_local_work_and_the_mlflow_modules_never_import_mlflow(tmp_path: Path) -> None:
    done, imported = _run(tmp_path, LOCAL_WORK, str(tmp_path / "runs"))

    assert done.returncode == 0, done.stdout + done.stderr
    assert not imported


def test_naming_a_server_is_what_imports_it(tmp_path: Path) -> None:
    """The control: the mark does appear when mlflow is asked for."""
    script = (
        "from novafabric.adapters.mlflow import lookup_run\n"
        "print(lookup_run('abc123', tracking_uri='http://127.0.0.1:1').status)\n"
    )
    done, imported = _run(tmp_path, script)

    assert (done.stdout.strip(), imported) == ("client_missing", True), done.stderr


@pytest.mark.parametrize("group", ["core", "extras", "lock"])
def test_no_install_of_novafabric_brings_mlflow(group: str) -> None:
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    if group == "core":
        names = project["dependencies"]
    elif group == "extras":
        names = [r for extra in project["optional-dependencies"].values() for r in extra]
    else:
        lock = tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))
        names = [package["name"] for package in lock["package"]]
    assert names
    assert [name for name in names if name.lower().startswith("mlflow")] == []
