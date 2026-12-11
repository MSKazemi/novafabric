"""``nova classify from-capsule`` classifies what the capsule declares, or nothing.

A capsule with no ``asset`` block was classified as domain ``general`` and ended
in exit 0, a tier for a system nobody had described.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _classify(tmp_path: Path, manifest: dict[str, Any]) -> tuple[int, str]:
    (tmp_path / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    result = runner.invoke(
        app, ["classify", "from-capsule", str(tmp_path)], env={"COLUMNS": "300"}
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    return result.exit_code, result.output


@pytest.mark.parametrize(
    ("asset", "missing"),
    [
        (None, ["asset.domain", "asset.description"]),
        ({}, ["asset.domain", "asset.description"]),
        ({"description": "a helper"}, ["asset.domain"]),
        ({"domain": "finance"}, ["asset.description"]),
        ({"domain": None, "description": "a helper"}, ["asset.domain"]),
        ({"domain": " ", "description": "a helper"}, ["asset.domain"]),
        ({"domain": "finance", "description": ["x"]}, ["asset.description"]),
    ],
    ids=["no-asset", "empty-asset", "no-domain", "no-description", "null", "blank", "list"],
)
def test_missing_fields_are_named_and_nothing_is_classified(
    tmp_path: Path, asset: dict[str, Any] | None, missing: list[str]
) -> None:
    manifest: dict[str, Any] = {"run_id": "r1"}
    if asset is not None:
        manifest["asset"] = asset
    code, output = _classify(tmp_path, manifest)
    assert code == 2, output
    for field in missing:
        assert field in output
    assert "Risk Classification" not in output


def test_declared_properties_are_used(tmp_path: Path) -> None:
    """Same system as ``classify run --biometrics``: prohibited, exit 1."""
    code, output = _classify(
        tmp_path,
        {
            "run_id": "r1",
            "asset": {
                "domain": "law_enforcement",
                "description": "real-time surveillance of a public space",
                "deployment_context": "street cameras",
                "uses_biometrics": True,
            },
        },
    )
    assert code == 1, output


def test_invalid_declared_property_is_refused(tmp_path: Path) -> None:
    code, output = _classify(
        tmp_path,
        {"asset": {"domain": "finance", "description": "d", "uses_biometrics": "perhaps"}},
    )
    assert code == 2, output
    assert "uses_biometrics" in output
