"""A misspelt chart value must not leave a protection off (schema checks, no helm)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "novafabric"


def _errors(values: dict[str, Any]) -> list[str]:
    schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
    return [error.message for error in jsonschema.Draft7Validator(schema).iter_errors(values)]


def _without_nulls(values: dict[str, Any]) -> dict[str, Any]:
    """Helm drops a key an overlay sets to null before it reads the schema."""
    return {
        key: _without_nulls(value) if isinstance(value, dict) else value
        for key, value in values.items()
        if value is not None
    }


@pytest.mark.parametrize(
    "values",
    [
        {"networkPolicy": {"enable": True}},
        {"networkpolicy": {"enabled": True}},
        {"networkPolicies": {"enabled": True}},
        {"externalDatabase": {"requireExistingSecrets": True}},
    ],
)
def test_a_misspelt_protection_is_refused(values: dict[str, Any]) -> None:
    assert _errors(values)


@pytest.mark.parametrize("name", sorted(p.name for p in CHART.glob("values*.yaml")))
def test_the_shipped_values_are_accepted(name: str) -> None:
    values = yaml.safe_load((CHART / name).read_text(encoding="utf-8"))
    assert _errors(_without_nulls(values)) == []


def test_other_unknown_values_are_still_allowed() -> None:
    assert _errors({"global": {"x": 1}, "team": "a", "networkPolicy": {"enabled": True}}) == []
