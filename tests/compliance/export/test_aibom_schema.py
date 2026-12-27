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


def test_recorded_datasets_validate_against_the_cyclonedx_1_7_schema(tmp_path: Path) -> None:
    capsule = tmp_path / "recorded"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text('{"run_id": "run 1"}', encoding="utf-8")
    records = [
        {"asset_ref": "eval set@2", "registry": "remote"},
        {"requested_ref": "dataset:ghost@production", "resolved_version": "unknown"},
    ]
    (capsule / "assets.jsonl").write_text(
        "".join(f"{json.dumps(r)}\n" for r in records) + "{torn\n", encoding="utf-8"
    )
    exporter = AIBOMExporter()

    payload = exporter.to_payload(exporter.build_aibom(capsule, citations=True, tlp="TLP:GREEN"))

    assert [e.message for e in _validator().iter_errors(payload)] == []
    assert [c["type"] for c in payload["components"]] == ["data", "data"]
    assert exporter.validate(payload) == []


def _cited_payload(tmp_path: Path, **extra: Any) -> dict[str, Any]:
    capsule = tmp_path / "cited"
    capsule.mkdir()
    manifest = {
        "run_id": "run 1",
        "model": "example-model",
        "inclusion_proof": {"log": "nf-tlog", "tree_size": 42, "proof": ["ab", "cd"]},
        "lineage_datasets": [{"name": "my data", "hash": "sha256:" + "A1" * 32}, "plain"],
        **extra,
    }
    (capsule / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
    exporter = AIBOMExporter()
    return exporter.to_payload(
        exporter.build_aibom(capsule, citations=True, model_card_ref="auto")
    )


def _evidence(component: dict[str, Any]) -> dict[str, Any]:
    [found] = [r for r in component["externalReferences"] if r["type"] == "evidence"]
    return found


def test_cited_export_validates_against_the_cyclonedx_1_7_schema(tmp_path: Path) -> None:
    payload = _cited_payload(tmp_path, model_digest="sha256:" + "b2" * 32)
    assert [e.message for e in _validator().iter_errors(payload)] == []
    assert AIBOMExporter.validate(payload) == []
    model, dataset, plain = payload["components"]
    assert model["hashes"] == [{"alg": "SHA-256", "content": "b2" * 32}]
    assert _evidence(model)["url"] == "capsule://run%201/outputs/model"
    assert _evidence(model)["properties"] == [
        {"name": "nova:log", "value": "nf-tlog"},
        {"name": "nova:log_tree_size", "value": "42"},
        {"name": "nova:log_proof", "value": '["ab", "cd"]'},
    ]
    assert _evidence(dataset)["url"] == "capsule://run%201/datasets/my%20data"
    assert _evidence(dataset)["hashes"] == [{"alg": "SHA-256", "content": "a1" * 32}]
    # No digest of its own: bound to the capsule's.
    assert _evidence(plain)["hashes"] == _evidence(model)["hashes"]


def test_cited_export_with_a_malformed_digest_stays_schema_valid(tmp_path: Path) -> None:
    payload = _cited_payload(
        tmp_path,
        model_digest="sha256:short",
        lineage_datasets=[{"name": "d", "hash": "md5:aa11"}],
    )
    assert [e.message for e in _validator().iter_errors(payload)] == []
    model, dataset = payload["components"]
    assert "hashes" not in model and "hashes" not in dataset
    # What was recorded is kept, but never presented as a SHA-256.
    assert {"name": "nova:recorded_model_digest", "value": "sha256:short"} in model["properties"]
    assert {"name": "nova:recorded_digest", "value": "md5:aa11"} in dataset["properties"]
    assert _evidence(dataset)["hashes"] == _evidence(model)["hashes"]


def test_validate_rejects_a_capsule_evidence_reference_without_a_digest(
    tmp_path: Path,
) -> None:
    payload = _cited_payload(tmp_path)
    del _evidence(payload["components"][0])["hashes"]
    errors = AIBOMExporter.validate(payload)
    assert any("evidence reference has no digest" in e for e in errors)


def test_schema_rejects_a_key_outside_the_model_card(tmp_path: Path) -> None:
    payload = _payload(tmp_path)
    payload["components"][0]["modelCard"]["limitations"] = ["English only"]
    errors = [e.message for e in _validator().iter_errors(payload)]
    assert any("limitations" in message for message in errors)
