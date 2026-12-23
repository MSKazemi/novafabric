"""The wheel that goes to PyPI is installed and run before it is uploaded.

``publish-pypi.yml`` builds its own distributions, so CI's wheel jobs say nothing about the
file that is uploaded. This file covers:

* the check (``scripts/smoke_built_wheel.py``), against a stand-in ``nova`` executable:
  each way a broken wheel shows up fails;
* the wiring: the job that runs it holds no publishing permission, and ``publish`` needs it.

Not covered here (needs a runner): building and installing the real wheel.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"
VERSION = "9.8.7"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "smoke_built_wheel", REPO / "scripts" / "smoke_built_wheel.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


smoke = _load()

# A ``nova`` that behaves like a healthy install. Each test breaks one behaviour.
FAKE_NOVA = """\
#!{python}
import os, pathlib, sys
command = sys.argv[1]
if command == "--version":
    print({version_line!r})
elif command == "capture":
    leaked = sorted(k for k in os.environ if k.startswith("NOVAFABRIC_"))
    if leaked != ["NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_HOME"]:
        sys.exit("ambient NovaFabric settings reached the smoke: %s" % leaked)
    for i in range({capsules}):
        pathlib.Path(os.environ["NOVAFABRIC_CAPSULE_DIR"], "cap%d" % i).mkdir(parents=True)
    sys.exit({capture_rc})
elif command == "validate":
    if not pathlib.Path(sys.argv[2]).is_dir():
        sys.exit("no capsule at " + sys.argv[2])
    sys.exit({validate_rc})
"""


def _install(
    tmp_path: Path,
    *,
    version_line: str = f"novafabric {VERSION} (build {SHA})",
    capsules: int = 1,
    capture_rc: int = 0,
    validate_rc: int = 0,
) -> dict[str, Any]:
    """A stand-in venv and project; returns the arguments of :func:`smoke.run_smoke`."""
    prefix = tmp_path / "venv"
    package = prefix / "lib" / "site-packages" / "novafabric"
    (package / "schemas").mkdir(parents=True)
    (package / "schemas" / "one.json").write_text("{}", encoding="utf-8")
    nova = prefix / "bin" / "nova"
    nova.parent.mkdir()
    nova.write_text(
        FAKE_NOVA.format(
            python=sys.executable,
            version_line=version_line,
            capsules=capsules,
            capture_rc=capture_rc,
            validate_rc=validate_rc,
        ),
        encoding="utf-8",
    )
    nova.chmod(0o755)
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        "[tool.hatch.build.targets.wheel.force-include]\n"
        '"schemas/one.json" = "novafabric/schemas/one.json"\n',
        encoding="utf-8",
    )
    return {
        "version": VERSION,
        "sha": SHA,
        "pyproject": pyproject,
        "prefix": prefix,
        "package_dir": package,
        "installed_version": VERSION,
    }


def test_a_healthy_install_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A developer's or runner's own settings must not reach the smoke.
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "live"))
    monkeypatch.setenv("NOVAFABRIC_CAPTURE_LEVEL", "off")
    smoke.run_smoke(**_install(tmp_path))
    assert not (tmp_path / "live").exists()


@pytest.mark.parametrize(
    ("broken", "says"),
    [
        ({"version_line": f"novafabric 9.8.6 (build {SHA})"}, "--version"),
        ({"version_line": f"novafabric {VERSION} (build {OTHER})"}, "--version"),
        ({"version_line": f"novafabric {VERSION} (build unknown)"}, "--version"),
        ({"capture_rc": 3}, "capture"),
        ({"capsules": 0}, "capsule"),
        ({"capsules": 2}, "capsule"),
        ({"validate_rc": 1}, "validate"),
    ],
    ids=["version", "commit", "unstamped", "capture-fails", "no-capsule", "two", "invalid"],
)
def test_a_wheel_that_does_not_work_fails(
    tmp_path: Path, broken: dict[str, Any], says: str
) -> None:
    with pytest.raises(smoke.SmokeError, match=says):
        smoke.run_smoke(**_install(tmp_path, **broken))


def test_a_version_that_is_not_the_tag_fails(tmp_path: Path) -> None:
    args = _install(tmp_path) | {"installed_version": "9.8.6"}
    with pytest.raises(smoke.SmokeError, match="9.8.6"):
        smoke.run_smoke(**args)


def test_a_package_imported_from_outside_the_venv_fails(tmp_path: Path) -> None:
    args = _install(tmp_path) | {"package_dir": REPO / "src" / "novafabric"}
    with pytest.raises(smoke.SmokeError, match="not installed"):
        smoke.run_smoke(**args)


@pytest.mark.parametrize("empty_dir", [False, True], ids=["absent", "empty-directory"])
def test_a_missing_packaged_file_fails(tmp_path: Path, empty_dir: bool) -> None:
    args = _install(tmp_path)
    target = args["package_dir"] / "schemas" / "one.json"
    target.unlink()
    if empty_dir:
        target.mkdir()
    with pytest.raises(smoke.SmokeError, match="novafabric/schemas/one.json"):
        smoke.run_smoke(**args)


def test_the_repository_pyproject_lists_packaged_files_to_check() -> None:
    # An empty list would make the check above pass for free.
    assert smoke.force_include_targets(REPO / "pyproject.toml")


def test_the_command_refuses_an_interpreter_without_the_wheel(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smoke.importlib.util, "find_spec", lambda name: None)
    argv = ["--version", VERSION, "--sha", SHA, "--pyproject", str(REPO / "pyproject.toml")]
    assert smoke.main(argv) == 1
    assert "::error::" in capsys.readouterr().err


# ---- the workflow -------------------------------------------------------------------


def _jobs() -> dict[str, Any]:
    path = REPO / ".github" / "workflows" / "publish-pypi.yml"
    return dict(yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"])


def test_nothing_is_uploaded_to_pypi_unless_the_smoke_passed() -> None:
    jobs = _jobs()
    assert set(jobs["publish"]["needs"]) == {"ci-green", "build", "smoke"}
    assert jobs["smoke"]["needs"] == "build"
    # `always()` or a soft failure would let publish run after a failed smoke.
    assert "always()" not in str(jobs["publish"].get("if"))
    assert not jobs["smoke"].get("continue-on-error")
    assert not any(s.get("continue-on-error") for s in jobs["smoke"]["steps"])
    assert not any(s.get("if") for s in jobs["smoke"]["steps"])


def test_the_smoke_job_cannot_attest_or_publish() -> None:
    """It runs the built package and its dependencies, so it gets no token worth having."""
    job = _jobs()["smoke"]
    assert job["permissions"] == {"contents": "read"}
    assert "environment" not in job


def test_the_smoke_job_runs_the_uploaded_wheel_against_locked_dependencies() -> None:
    steps = _jobs()["smoke"]["steps"]
    download = next(s for s in steps if "download-artifact" in str(s.get("uses")))
    assert download["with"] == {"name": "dist", "path": "dist/"}
    script = "\n".join(str(s.get("run", "")) for s in steps)
    assert "uv build" not in script, "it must check the uploaded file, not a rebuild"
    assert "--require-hashes" in script
    assert "--no-deps dist/novafabric-*.whl" in script
    assert "uv pip check" in script, "the wheel's own requirements must hold"
    assert "scripts/smoke_built_wheel.py" in script
    assert '--version "${GITHUB_REF_NAME#v}"' in script and '--sha "$GITHUB_SHA"' in script
