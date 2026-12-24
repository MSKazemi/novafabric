"""The temporary keys and the intact bundle shared by the challenge tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from assurance_challenge import cases
from novafabric.cli.main import app


def init_home(home: Path) -> None:
    result = CliRunner().invoke(app, ["seal", "init", "--home", str(home)])
    assert result.exit_code == 0, result.output


def export_intact_bundle(kit: cases.Kit) -> Path:
    case = cases.build(kit, "P01", ["integrity"], kit.root / "bundle-source")
    bundle = kit.root / "intact.zip"
    result = CliRunner().invoke(
        app,
        ["export-evidence", str(case / "capsule"), "--key", str(kit.key("bundle-signer")),
         "-o", str(bundle)],
    )
    assert result.exit_code == 0, result.output
    return bundle


@pytest.fixture(scope="module")
def kit(tmp_path_factory: pytest.TempPathFactory) -> cases.Kit:
    return cases.Kit(tmp_path_factory.mktemp("kit"), init_home)


@pytest.fixture(scope="module")
def intact_bundle(kit: cases.Kit) -> Path:
    return export_intact_bundle(kit)
