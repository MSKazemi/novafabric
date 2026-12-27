"""The AI-BOM lists the datasets a run recorded, and no model it did not.

``record.asset`` and ``record_asset_consumption`` write ``assets.jsonl``; capture derives
``consumed`` edges in ``lineage.jsonl`` from it. The exporter used to read neither.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export.aibom import AIBOMDocument, AIBOMExporter

_HASH = "ab" * 32


def _capsule(
    tmp_path: Path,
    *,
    assets: list[Any] | None = None,
    lineage: list[Any] | None = None,
    calls: list[Any] | None = None,
) -> Path:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: R1\n", encoding="utf-8")
    for name, records in (
        ("assets.jsonl", assets),
        ("lineage.jsonl", lineage),
        ("model-calls.jsonl", calls),
    ):
        if records is not None:
            lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
            (capsule / name).write_text("".join(f"{line}\n" for line in lines), "utf-8")
    return capsule


def _consumption(ref: str) -> dict[str, Any]:
    return {"asset_ref": ref, "registry": "local", "status_at_consumption": "production"}


def _edge(ref: str) -> dict[str, Any]:
    return {
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": "R1"},
        "target": {"kind": "asset", "asset_ref": ref, "registry": "local"},
    }


def _resolved(kind: str, name: str, version: str) -> dict[str, Any]:
    return {
        **_consumption(f"{name}@{version}"),
        "resolution": {
            "asset_type": kind,
            "asset_name": name,
            "requested_ref": f"{kind}:{name}@production",
            "resolved_version": version,
            "resolved_content_hash": f"sha256:{_HASH}",
        },
    }


def _unresolved(ref: str) -> dict[str, Any]:
    return {"requested_ref": ref, "registry": "local", "resolved_version": "unknown"}


def _data(document: AIBOMDocument) -> dict[tuple[str, str], dict[str, list[str]]]:
    found: dict[tuple[str, str], dict[str, list[str]]] = {}
    for component in document.components:
        if component.type != "data":
            continue
        props: dict[str, list[str]] = {}
        for prop in component.properties:
            props.setdefault(prop["name"].removeprefix("nova:"), []).append(prop["value"])
        assert (component.name, component.version) not in found
        found[(component.name, component.version)] = props
    return found


def test_a_dataset_named_by_both_files_is_listed_once(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        assets=[_resolved("dataset", "corpus", "3"), _consumption("corpus@3")],
        lineage=[_edge("corpus@3")],
    )

    found = _data(AIBOMExporter().build_aibom(capsule))

    assert list(found) == [("corpus", "3")]
    assert found[("corpus", "3")]["asset_type"] == ["dataset"]
    assert found[("corpus", "3")]["dataset_resolution"] == ["resolved"]
    assert found[("corpus", "3")]["recorded_in"] == ["assets.jsonl", "lineage.jsonl"]


@pytest.mark.parametrize("source", ["assets", "lineage"])
def test_either_file_alone_is_enough(tmp_path: Path, source: str) -> None:
    record = _consumption("eval-set@2") if source == "assets" else _edge("eval-set@2")
    capsule = _capsule(tmp_path, **{source: [record]})

    found = _data(AIBOMExporter().build_aibom(capsule))

    assert found[("eval-set", "2")]["asset_type"] == ["not-recorded"]
    assert found[("eval-set", "2")]["dataset_resolution"] == ["reported"]
    assert found[("eval-set", "2")]["recorded_in"] == [f"{source}.jsonl"]


def test_an_unresolved_reference_has_no_version_and_no_hash(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, assets=[_unresolved("dataset:ghost@production")] * 2)

    document = AIBOMExporter().build_aibom(capsule, citations=True)

    found = _data(document)
    assert list(found) == [("ghost", "")]
    assert found[("ghost", "")]["dataset_resolution"] == ["unresolved"]
    assert found[("ghost", "")]["requested_ref"] == ["dataset:ghost@production"]
    assert document.components[0].hashes == []


def test_an_unresolved_version_the_run_also_reported_is_one_dataset(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        assets=[_unresolved("dataset:train@1.0.0"), _consumption("train@1.0.0")],
        lineage=[_edge("train@1.0.0")],
    )

    found = _data(AIBOMExporter().build_aibom(capsule))

    assert list(found) == [("train", "1.0.0")]
    assert found[("train", "1.0.0")]["asset_type"] == ["dataset"]
    assert found[("train", "1.0.0")]["dataset_resolution"] == ["reported"]


def test_an_asset_recorded_as_something_else_is_not_listed(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        assets=[_resolved("prompt", "triage", "2"), _unresolved("tool:search@prod")],
        lineage=[_edge("triage@2")],
    )

    assert _data(AIBOMExporter().build_aibom(capsule)) == {}


@pytest.mark.parametrize(("citations", "expected"), [(False, []), (True, [_HASH])])
def test_a_recorded_hash_is_written_with_citations(
    tmp_path: Path, citations: bool, expected: list[str]
) -> None:
    capsule = _capsule(tmp_path, assets=[_resolved("dataset", "corpus", "3")])

    document = AIBOMExporter().build_aibom(capsule, citations=citations)

    (component,) = [c for c in document.components if c.type == "data"]
    assert [h["content"] for h in component.hashes] == expected


def test_no_include_datasets_leaves_recorded_datasets_out(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, assets=[_consumption("corpus@3"), "{torn"])

    document = AIBOMExporter().build_aibom(capsule, include_datasets=False)

    assert _data(document) == {}
    assert document.left_out == {}


def test_damaged_records_are_counted_and_said_in_the_bom(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        assets=[_consumption("kept@1"), "{torn", {"registry": "local"}, {"asset_ref": 5}],
        lineage=[
            {"edge_type": "consumed", "target": {"kind": "asset"}},
            {"source": {}},
            {"edge_type": "produced_by"},
        ],
    )

    document = AIBOMExporter().build_aibom(capsule)

    assert list(_data(document)) == [("kept", "1")]
    assert document.left_out == {"assets.jsonl": 3, "lineage.jsonl": 2}
    said = [
        p["value"]
        for p in document.metadata["properties"]
        if p["name"] == "nova:records_left_out"
    ]
    assert said == ["assets.jsonl: 3", "lineage.jsonl: 2"]


@pytest.mark.parametrize("name", ["assets.jsonl", "lineage.jsonl"])
def test_a_dataset_file_that_cannot_be_read_fails_the_export(
    tmp_path: Path, name: str
) -> None:
    capsule = _capsule(tmp_path)
    (capsule / name).mkdir()
    out = tmp_path / "aibom.json"

    result = CliRunner().invoke(app, ["export-aibom", str(capsule), "-o", str(out)])

    assert result.exit_code == 1, result.output
    assert not out.exists()


def test_the_command_warns_about_a_damaged_asset_line(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, assets=["{torn"])
    out = tmp_path / "aibom.json"

    result = CliRunner().invoke(app, ["export-aibom", str(capsule), "-o", str(out)])

    assert result.exit_code == 0, result.output
    assert "1 line of assets.jsonl could not be read" in result.stderr


def test_a_reference_appended_after_capture_is_still_masked(tmp_path: Path) -> None:
    secret = "hunter2" + "pass"  # built so that no scanner takes this file for a leak
    ref = f"s3://user:{secret}@host/data"
    capsule = _capsule(tmp_path, assets=[_consumption(ref)], lineage=[_edge(ref)])
    out = tmp_path / "aibom.json"

    result = CliRunner().invoke(app, ["export-aibom", str(capsule), "-o", str(out)])

    assert result.exit_code == 0, result.output
    assert secret not in out.read_text(encoding="utf-8")
    assert [version for _, version in _data(AIBOMExporter().build_aibom(capsule))] == [""]


def test_calls_that_name_no_model_are_marked_as_such(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path, calls=[{"gen_ai.response.model": "m"}, {"duration_ms": 1}]
    )

    document = AIBOMExporter().build_aibom(capsule, model_card_ref="auto")

    named = {c.name: c for c in document.components}
    assert sorted(named) == ["m", "unknown-model"]
    assert {"name": "nova:model_name", "value": "not-recorded"} in (
        named["unknown-model"].properties
    )
    assert named["unknown-model"].external_references == []
