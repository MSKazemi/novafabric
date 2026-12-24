"""A pricing catalog that cannot be decoded or parsed is a PricingCatalogError (ADR-0133).

``load_catalog_file`` promises PricingCatalogError on any read, parse or
validation failure, and ``load_merged_catalog`` promises it never raises: a bad
layer is skipped with a warning. Undecodable bytes, an integer over Python's
digit limit and deep nesting escaped as other exception types, so the CLIs
crashed and the capture-time cost estimate lost every layer instead of one.
A non-finite price amount is refused like a negative one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.pricing import app as pricing_app
from novafabric.cost.pricing_catalog import (
    PricingCatalogError,
    load_catalog_file,
    load_merged_catalog,
)

runner = CliRunner()

_VALID_MODEL: dict[str, Any] = {
    "model_id": "local-model",
    "currency": "USD",
    "pricing": {"input": {"amount": 0.1, "unit": "per_1m"}},
}


def _all_output(result: Any) -> str:
    try:
        stderr = result.stderr or ""
    except ValueError:  # stderr not captured separately
        stderr = ""
    return result.output + stderr


@pytest.fixture(autouse=True)
def _isolated_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("home", "xdg", "project"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path / "project")
    return tmp_path


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("pricing.yaml", b"\xff\xfe not utf-8"),
        ("pricing.json", b'{"schema_version": "0.1.0", "models": [' + b"9" * 5000 + b"]}"),
        ("pricing.json", b"[" * 100_000 + b"]" * 100_000),
        ("pricing.yaml", b"[" * 100_000 + b"]" * 100_000),
    ],
    ids=["not-utf8", "json-huge-integer", "json-deep-nesting", "yaml-deep-nesting"],
)
def test_unparseable_file_is_a_catalog_error(
    tmp_path: Path, name: str, content: bytes
) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    with pytest.raises(PricingCatalogError):
        load_catalog_file(path)


@pytest.mark.parametrize("amount", [".inf", "-.inf", ".nan"])
def test_non_finite_amount_is_refused(tmp_path: Path, amount: str) -> None:
    path = tmp_path / "pricing.yaml"
    path.write_text(
        "schema_version: 0.1.0\n"
        "models:\n"
        "  - model_id: local-model\n"
        "    currency: USD\n"
        "    pricing:\n"
        f"      input: {{amount: {amount}, unit: per_1m}}\n",
        encoding="utf-8",
    )
    with pytest.raises(PricingCatalogError, match="invalid pricing catalog"):
        load_catalog_file(path)


def test_finite_amount_still_loads(tmp_path: Path) -> None:
    path = tmp_path / "pricing.yaml"
    path.write_text(
        yaml.safe_dump({"schema_version": "0.1.0", "models": [_VALID_MODEL]}),
        encoding="utf-8",
    )
    catalog = load_catalog_file(path)
    assert catalog.models[0].pricing.input is not None
    assert catalog.models[0].pricing.input.amount == 0.1


def test_merged_catalog_skips_only_the_undecodable_layer(tmp_path: Path) -> None:
    user_dir = tmp_path / "xdg" / "novafabric"
    user_dir.mkdir()
    (user_dir / "pricing.yaml").write_text(
        yaml.safe_dump({"schema_version": "0.1.0", "models": [_VALID_MODEL]}),
        encoding="utf-8",
    )
    project_dir = tmp_path / "project" / ".novafabric"
    project_dir.mkdir()
    (project_dir / "pricing.yaml").write_bytes(b"\xff\xfe")

    merged = load_merged_catalog(cwd=tmp_path / "project")

    assert merged.layers["local-model"] == "user"
    assert len(merged.warnings) == 1
    assert "'project' skipped" in merged.warnings[0]


def test_pricing_list_with_undecodable_project_catalog_warns(tmp_path: Path) -> None:
    project_dir = tmp_path / "project" / ".novafabric"
    project_dir.mkdir()
    (project_dir / "pricing.yaml").write_bytes(b"\xff\xfe")
    result = runner.invoke(pricing_app, ["list"])
    assert result.exception is None, _all_output(result)
    assert result.exit_code == 0
    assert "Warning: pricing catalog layer 'project' skipped" in _all_output(result)


def test_pricing_add_refuses_an_infinite_price(tmp_path: Path) -> None:
    result = runner.invoke(pricing_app, ["add", "local-model", "--input", "inf"])
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "invalid entry" in _all_output(result)
    assert not (tmp_path / "project" / ".novafabric" / "pricing.yaml").exists()


def test_pricing_add_with_undecodable_target_refuses_cleanly(tmp_path: Path) -> None:
    target = tmp_path / "pricing.yaml"
    target.write_bytes(b"\xff\xfe")
    result = runner.invoke(
        pricing_app, ["add", "local-model", "--input", "0.1", "--catalog", str(target)]
    )
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "refusing to modify malformed catalog" in _all_output(result)
    assert target.read_bytes() == b"\xff\xfe"


def test_pricing_add_image_says_the_price_is_not_used(tmp_path: Path) -> None:
    target = tmp_path / "pricing.yaml"
    result = runner.invoke(
        pricing_app, ["add", "local-model", "--image", "0.04", "--catalog", str(target)]
    )
    assert result.exit_code == 0, _all_output(result)
    assert "no call is priced with it" in result.stderr
    assert "no call is priced with it" not in result.stdout
    stored = yaml.safe_load(target.read_text(encoding="utf-8"))["models"][0]["pricing"]
    assert stored == {"image": {"amount": 0.04, "unit": "per_image"}}


def test_pricing_add_without_image_prints_no_note(tmp_path: Path) -> None:
    result = runner.invoke(
        pricing_app,
        ["add", "local-model", "--input", "0.1", "--catalog", str(tmp_path / "pricing.yaml")],
    )
    assert result.exit_code == 0, _all_output(result)
    assert result.stderr == ""
