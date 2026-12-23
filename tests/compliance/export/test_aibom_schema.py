"""The AI-BOM export against the official CycloneDX 1.7 JSON schema."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft7Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT7

from novafabric.compliance.export.aibom import AIBOMExporter

_SCHEMAS = Path(__file__).parents[2] / "fixtures" / "cyclonedx"


def _validator() -> Draft7Validator:
    schemas = {p.name: json.loads(p.read_text("utf-8")) for p in _SCHEMAS.glob("*.json")}
    registry: Registry[Any] = Registry().with_resources(
        (s["$id"], Resource.from_contents(s, default_specification=DRAFT7))
        for s in schemas.values()
    )
    return Draft7Validator(schemas["bom-1.7.schema.json"], registry=registry)


def _payload(tmp_path: Path) -> dict[str, Any]:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    manifest = {
        "run_id": "run-1",
        "model": "example-model",
        "provider": "example",
        "tools": ["search"],
        "limitations": "English only",
        "safety_notes": ["may hallucinate"],
        "bias_notes": "not assessed",
        "lineage_datasets": [{"name": "d", "version": "1", "type": "train"}],
    }
    (capsule / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
    (capsule / "eval_result.json").write_text(
        json.dumps({"metrics": [{"name": "accuracy", "value": 0.9}]}), encoding="utf-8"
    )
    exporter = AIBOMExporter()
    return exporter.to_payload(
        exporter.build_aibom(capsule, tlp="TLP:AMBER", model_card_ref="auto")
    )


def test_export_validates_against_the_cyclonedx_1_7_schema(tmp_path: Path) -> None:
    payload = _payload(tmp_path)
    assert [e.message for e in _validator().iter_errors(payload)] == []
    card = payload["components"][0]["modelCard"]
    # A bare string is one limitation, not one per character.
    assert card["considerations"]["technicalLimitations"] == ["English only"]


def test_schema_rejects_a_key_outside_the_model_card(tmp_path: Path) -> None:
    payload = _payload(tmp_path)
    payload["components"][0]["modelCard"]["limitations"] = ["English only"]
    errors = [e.message for e in _validator().iter_errors(payload)]
    assert any("limitations" in message for message in errors)
