"""Golden shapes of ``metadata.otlp.status_reasons`` and ``OTLPOutcomeUnknown``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

import novafabric
from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule_finalized

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp" / "outcome-unknown"
#: The packaged schemas, which ``nova validate`` uses.
SCHEMAS = Path(novafabric.__file__).parent / "schemas"


def _load(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(path.read_text())
    return loaded


def _check(instance: dict[str, Any], schema: str) -> None:
    jsonschema.validate(instance, _load(SCHEMAS / f"{schema}.schema.json"))


@pytest.fixture()
def manifest(tmp_path: Path) -> dict[str, Any]:
    result = ingest_otlp_json(_load(FIXTURES / "export.json"))
    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)
    loaded: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())
    return loaded


@pytest.mark.parametrize("kind", ["model", "tool"])
def test_ingest_writes_the_golden_status_and_error(kind: str) -> None:
    result = ingest_otlp_json(_load(FIXTURES / "export.json"))
    (record,) = result.model_calls if kind == "model" else result.tool_calls
    golden = _load(FIXTURES / f"{kind}-call-valid.json")
    assert (record["status"], record["error"]) == (golden["status"], golden["error"])


def test_ingest_writes_the_golden_reasons(manifest: dict[str, Any]) -> None:
    golden = _load(FIXTURES / "metadata-valid.json")
    assert manifest["metadata"]["otlp.status_reasons"] == golden["otlp.status_reasons"]
    _check(manifest, "run-capsule")


@pytest.mark.parametrize("kind", ["model", "tool"])
def test_the_golden_records_validate_and_the_invalid_ones_do_not(kind: str) -> None:
    _check(_load(FIXTURES / f"{kind}-call-valid.json"), f"{kind}-call")
    with pytest.raises(jsonschema.ValidationError):
        _check(_load(FIXTURES / f"{kind}-call-invalid.json"), f"{kind}-call")


def test_reasons_are_one_string_not_a_list(manifest: dict[str, Any]) -> None:
    manifest["metadata"].update(_load(FIXTURES / "metadata-invalid.json"))
    with pytest.raises(jsonschema.ValidationError):
        _check(manifest, "run-capsule")
