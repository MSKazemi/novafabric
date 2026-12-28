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


@pytest.mark.parametrize("dataset_hash", [False, True])
def test_a_prompt_of_the_same_name_gives_the_dataset_nothing(
    tmp_path: Path, dataset_hash: bool
) -> None:
    dataset = _resolved("dataset", "triage", "1")
    if dataset_hash:
        dataset["resolution"]["resolved_content_hash"] = "sha256:" + "cd" * 32
    else:
        del dataset["resolution"]["resolved_content_hash"]
    prompt = {**_resolved("prompt", "triage", "1"), "status_at_consumption": "archived"}
    capsule = _capsule(tmp_path, assets=[prompt, dataset], lineage=[_edge("triage@1")])

    document = AIBOMExporter().build_aibom(capsule, citations=True)

    (component,) = [c for c in document.components if c.type == "data"]
    assert [h["content"] for h in component.hashes] == (["cd" * 32] if dataset_hash else [])
    found = _data(document)[("triage", "1")]
    assert found["status_at_consumption"] == ["production"]
    assert found["requested_ref"] == ["dataset:triage@production"]


def test_a_content_hash_that_is_no_digest_is_not_written(tmp_path: Path) -> None:
    value = "sk-" + "proj-" + "A1b2C3d4" * 6  # built so that no scanner takes it for a key
    record = _resolved("dataset", "corpus", "3")
    record["resolution"]["resolved_content_hash"] = value
    capsule = _capsule(tmp_path, assets=[record])
    exporter = AIBOMExporter()

    document = exporter.build_aibom(capsule, citations=True)

    assert value not in json.dumps(exporter.to_payload(document))
    assert "recorded_digest_left_out" in _data(document)[("corpus", "3")]


def _envelope(nonce: str) -> str:
    return f"[NFPII:v1:SUBJECT_ID:sha256:{'9f' * 32}:{nonce * 24}:{'a' * 16}]"


@pytest.mark.parametrize(
    "marker",
    [
        "envelope",
        f"[REDACTED:sha256:{'9f' * 32}:EMAIL]",
        "[REDACTED:sha256:[REDACTED:together-api-key]:EMAIL]",
        # Overlapping detections, as one rule list.
        f"[REDACTED:sha256:{'9f' * 32}:EMAIL+SUBJECT_ID]",
    ],
)
def test_data_withheld_for_a_subject_is_marked_and_counted(
    tmp_path: Path, marker: str
) -> None:
    # Each envelope has its own nonce, as capture writes them.
    first, second = (
        (_envelope("1"), _envelope("2")) if marker == "envelope" else (marker, marker)
    )
    capsule = _capsule(
        tmp_path,
        assets=[_consumption(f"train-{first}@1")],
        lineage=[_edge(f"train-{second}@1")],
    )
    exporter = AIBOMExporter()

    document = exporter.build_aibom(capsule)

    written = json.dumps(exporter.to_payload(document))
    assert "NFPII:" not in written
    assert "9f9f" not in written
    assert list(_data(document)) == [("train-[pii-withheld]", "1")]
    said = {(p["name"], p["value"]) for p in document.metadata["properties"]}
    assert ("nova:records_with_withheld_name", "assets.jsonl: 1") in said
    assert ("nova:records_with_withheld_name", "lineage.jsonl: 1") in said
    assert "nova:pii_withheld" in {name for name, _ in said}


def test_model_data_of_a_run_without_a_model_call_is_kept(tmp_path: Path) -> None:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    manifest = {
        "run_id": "R1",
        "limitations": "English only",
        "safety_notes": ["may be wrong"],
        "bias_notes": "not assessed",
        "model_digest": "sha256:" + "ee" * 32,
    }
    (capsule / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
    (capsule / "eval_result.json").write_text(
        json.dumps({"metrics": [{"name": "accuracy", "value": 0.9}]}), encoding="utf-8"
    )

    document = AIBOMExporter().build_aibom(
        capsule, citations=True, model_card_ref="https://example.org/card.md"
    )

    (model,) = document.components
    assert {"name": "nova:model_calls", "value": "none"} in model.properties
    assert model.description.startswith("Placeholder, not a captured model")
    assert model.hashes == [{"alg": "SHA-256", "content": "ee" * 32}]
    assert [r["type"] for r in model.external_references] == ["model-card", "evidence"]
    assert model.model_card is not None
    assert sorted(model.model_card) == ["considerations", "quantitativeAnalysis"]


def test_a_citation_without_a_model_goes_on_the_run(tmp_path: Path) -> None:
    document = AIBOMExporter().build_aibom(
        _capsule(tmp_path), citations=True, model_card_ref="auto"
    )

    assert document.components == []
    (reference,) = document.metadata["component"]["externalReferences"]
    assert reference["type"] == "evidence"
    assert "nova:model_card_ref" in {p["name"] for p in document.metadata["properties"]}


def test_a_name_without_a_utf8_form_does_not_fail_the_export(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, assets=['{"asset_ref": "x\\ud800@1"}'])

    document = AIBOMExporter().build_aibom(capsule, citations=True)

    assert list(_data(document)) == [("x\ufffd", "1")]


def test_a_long_version_is_cut_and_marked(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, assets=[_consumption("d@" + "1" * 2000)])

    (component,) = AIBOMExporter().build_aibom(capsule).components

    assert len(component.version) == 1024
    assert component.version.endswith("...[cut]")
    assert {"name": "nova:version_cut", "value": "2000 characters recorded"} in (
        component.properties
    )


def test_datasets_that_do_not_fit_are_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = 72 * 1024
    monkeypatch.setattr("novafabric.compliance.export.aibom.MAX_AIBOM_BYTES", limit)
    records = [_consumption(f"dataset:d{i:03d}@1") for i in range(200)]
    capsule = _capsule(tmp_path, assets=records)
    out = tmp_path / "aibom.json"

    result = CliRunner().invoke(app, ["export-aibom", str(capsule), "-o", str(out)])

    assert result.exit_code == 0, result.output
    assert out.stat().st_size <= limit
    written = json.loads(out.read_text(encoding="utf-8"))
    listed = len(written["components"])
    assert 0 < listed < 200
    (said,) = [
        p["value"]
        for p in written["metadata"]["properties"]
        if p["name"] == "nova:datasets_left_out"
    ]
    assert said.startswith(f"{200 - listed}: ")
    assert f"too large to read: {200 - listed}" in result.stderr


@pytest.mark.parametrize(
    "prompt",
    [
        {"resolved_version": "1"},
        {"resolved_version": "unknown"},
    ],
    ids=["resolved", "unresolved"],
)
def test_a_withheld_name_shared_with_a_prompt_is_still_listed(
    tmp_path: Path, prompt: dict[str, str]
) -> None:
    if prompt["resolved_version"] == "unknown":
        record = _unresolved(f"prompt:{_envelope('1')}@1")
    else:
        record = _resolved("prompt", _envelope("1"), "1")
    capsule = _capsule(tmp_path, assets=[record, _consumption(f"{_envelope('2')}@1")])

    found = _data(AIBOMExporter().build_aibom(capsule))

    assert list(found) == [("[pii-withheld]", "1")]
    assert found[("[pii-withheld]", "1")]["asset_type"] == ["not-recorded"]
    assert found[("[pii-withheld]", "1")]["withheld_records"] == ["assets.jsonl: 1"]


@pytest.mark.parametrize("datasets", [0, 400])
def test_a_large_citation_does_not_take_the_file_over_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, datasets: int
) -> None:
    limit = 300 * 1024
    monkeypatch.setattr("novafabric.compliance.export.aibom.MAX_AIBOM_BYTES", limit)
    capsule = tmp_path / "cap"
    capsule.mkdir()
    proof = {"log": "l", "tree_size": 1, "proof": "p" * 100_000}
    (capsule / "capsule.yaml").write_text(
        json.dumps({"run_id": "R1", "inclusion_proof": proof}), encoding="utf-8"
    )
    (capsule / "assets.jsonl").write_text(
        "".join(
            f"{json.dumps(_consumption(f'dataset:d{i:03d}@1'))}\n" for i in range(datasets)
        ),
        encoding="utf-8",
    )
    exporter = AIBOMExporter()

    document = exporter.build_aibom(capsule, citations=True)
    out = exporter.export_json(document, tmp_path / "aibom.json")

    assert out.stat().st_size <= limit
    assert bool(document.components) == bool(datasets)
    assert len(document.components) + document.datasets_left_out == datasets


@pytest.mark.parametrize("where", ["assets", "manifest"])
def test_a_dataset_that_cannot_fit_is_not_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    monkeypatch.setattr("novafabric.compliance.export.aibom.MAX_AIBOM_BYTES", 500 * 1024)
    method = "_dataset_component" if where == "assets" else "_manifest_dataset_component"
    real = getattr(AIBOMExporter, method)
    built: list[Any] = []

    def counted(self: AIBOMExporter, dataset: Any, run_id: str, **options: Any) -> Any:
        built.append(dataset)
        return real(self, dataset, run_id, **options)

    monkeypatch.setattr(AIBOMExporter, method, counted)
    capsule = tmp_path / "cap"
    capsule.mkdir()
    manifest: dict[str, Any] = {"run_id": "R1", "inclusion_proof": {"proof": "p" * 100_000}}
    names = [f"d{i:03d}" for i in range(400)]
    if where == "manifest":
        manifest["lineage_datasets"] = names
    else:
        (capsule / "assets.jsonl").write_text(
            "".join(f"{json.dumps(_consumption(f'dataset:{n}@1'))}\n" for n in names),
            encoding="utf-8",
        )
    (capsule / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")

    document = AIBOMExporter().build_aibom(capsule, citations=True)

    assert 0 < len(built) <= len(document.components) + 1
    assert len(document.components) + document.datasets_left_out == len(names)


def test_no_recorded_dataset_is_listed_when_a_model_does_not_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.compliance.export.aibom.MAX_AIBOM_BYTES", 100 * 1024)
    capsule = _capsule(tmp_path, assets=[_consumption("dataset:corpus@1")])
    (capsule / "capsule.yaml").write_text(
        json.dumps({"run_id": "R1", "model": "m" * 200_000}), encoding="utf-8"
    )

    document = AIBOMExporter().build_aibom(capsule)

    assert document.components == []
    assert (document.components_left_out, document.datasets_left_out) == (1, 1)


@pytest.mark.parametrize("marker", ["[MASKED:email]", "[REDACTED:a-rule]", "[REDACTED]"])
def test_a_masked_name_drops_no_record_and_says_it_may_be_several(
    tmp_path: Path, marker: str
) -> None:
    capsule = _capsule(
        tmp_path,
        assets=[_resolved("prompt", marker, "1"), _consumption(f"{marker}@1")],
    )
    (capsule / "capsule.yaml").write_text(
        json.dumps({"run_id": "R1", "lineage_datasets": [{"name": marker, "version": "1"}]}),
        encoding="utf-8",
    )

    document = AIBOMExporter().build_aibom(capsule)

    listed, recorded = (c for c in document.components if c.type == "data")
    assert listed.name == recorded.name == marker
    said = {(prop["name"], prop["value"]) for prop in recorded.properties}
    assert ("nova:name_withheld", "mask") in said
    assert ("nova:withheld_records", "assets.jsonl: 1") in said
    assert "nova:names_masked" in {p["name"] for p in document.metadata["properties"]}


def test_the_generate_route_counts_what_did_not_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    monkeypatch.setattr("novafabric.compliance.export.aibom.MAX_AIBOM_BYTES", 40_000)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    runs = tmp_path / "runs"
    runs.mkdir()
    _capsule(runs, assets=[_consumption(f"dataset:d{i:03d}@1") for i in range(200)])
    server = create_app(token="t", capsule_dir=runs, db_path=tmp_path / "registry.db")

    with TestClient(server) as client:
        answer = client.post(
            "/api/aibom/generate",
            headers={"Authorization": "Bearer t", "Host": "localhost"},
            json={"all": True},
        ).json()

    assert answer["written"] == 1, answer
    assert answer["datasets_left_out"] > 0
    assert answer["components_left_out"] == 0
