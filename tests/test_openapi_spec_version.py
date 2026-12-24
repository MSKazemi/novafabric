"""``api/openapi.yaml`` states the version that ``pyproject.toml`` states.

A virtualenv synced before the last release once made the generator write the old
number into the committed spec.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def _check(spec_path: Path) -> None:
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    stated = yaml.safe_load(spec_path.read_text(encoding="utf-8"))["info"]["version"]
    assert stated == project["version"], (
        f"{spec_path.name} says {stated}, pyproject.toml says {project['version']} — "
        "run: uv run python scripts/gen_openapi.py"
    )


def test_committed_spec_version_matches_pyproject() -> None:
    _check(REPO_ROOT / "api" / "openapi.yaml")


def test_a_stale_spec_version_is_rejected(tmp_path: Path) -> None:
    stale = tmp_path / "openapi.yaml"
    stale.write_text("info:\n  version: 0.0.0\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="says 0.0.0"):
        _check(stale)


def test_generator_ignores_the_installed_version(monkeypatch: pytest.MonkeyPatch) -> None:
    # Only this package: other dependencies read their own versions while importing.
    installed = importlib.metadata.version
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda name: "0.0.0" if name == "novafabric" else installed(name),
    )
    spec = importlib.util.spec_from_file_location(
        "gen_openapi", REPO_ROOT / "scripts" / "gen_openapi.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.build_spec()["info"]["version"] == module._project_version() != "0.0.0"
