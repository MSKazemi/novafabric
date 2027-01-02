"""OpenLineage export reads ``lineage.jsonl`` one ``\\n``-terminated record at a time."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.lineage._openlineage import build_events_from_capsule

MANIFEST = "run_id: R2\ncommand: [a]\nexit_code: 0\n"


def _export(capsule_dir: Path, lineage: str) -> tuple[dict[str, Any], dict[str, int]]:
    """The terminal event, and what the export says it left out."""
    (capsule_dir / "capsule.yaml").write_text(MANIFEST)
    (capsule_dir / "lineage.jsonl").write_text(lineage, encoding="utf-8")
    skipped: dict[str, int] = {}
    return build_events_from_capsule(capsule_dir, skipped=skipped)[1], skipped


def _outputs(capsule_dir: Path, lineage: str) -> list[str]:
    return [o["name"] for o in _export(capsule_dir, lineage)[0]["outputs"]]


def _consumed(**target: Any) -> str:
    return json.dumps({"edge_type": "consumed", "target": {"kind": "asset", **target}}) + "\n"


GOOD = _consumed(asset_ref="docs@1.2.0", registry="local")


def test_u2028_in_a_path_does_not_drop_the_output(tmp_path: Path) -> None:
    edge = {
        "edge_type": "produced_by",
        "source": {
            "kind": "artifact",
            "artifact_ref": {"capsule_run_id": "R2", "path": "x\u2028y"},
        },
    }
    lineage = json.dumps(edge, ensure_ascii=False) + "\n"
    assert _outputs(tmp_path, lineage) == ["artifact:R2:x\u2028y"]


def test_lines_that_are_not_edges_are_left_out_and_counted(tmp_path: Path) -> None:
    event, skipped = _export(tmp_path, '[1]\nnull\n{"edge_type": \n\n' + GOOD)
    assert event["outputs"] == []
    assert [i["name"] for i in event["inputs"]] == ["docs@1.2.0"]
    assert skipped == {"lineage.jsonl": 3}  # the empty line is not a record


@pytest.mark.parametrize(
    "line",
    [
        "[" * 100_000,
        '{"edge_type": "consumed", "n": ' + "9" * 5000 + "}",
        '{"edge_type": ["consumed"]}',
        '{"edge_type": "consumed", "target": "docs@1.2.0"}',
        '{"edge_type": "consumed", "target": null}',
        _consumed(asset_ref=["docs@1.2.0"]).strip(),
        _consumed(asset_ref="docs@1.2.0", registry=7).strip(),
        _consumed(registry="local").strip(),
        '{"edge_type": "replayed_from", "target": [1]}',
        '{"edge_type": "replayed_from", "target": {"kind": "run", "run_id": 5}}',
        '{"edge_type": "produced_by", "source": "x"}',
        '{"edge_type": "produced_by", "source": {"kind": "artifact", "artifact_ref": "x"}}',
        '{"edge_type": "produced_by", "source": {"artifact_ref": {"path": 5}}}',
    ],
    ids=lambda line: line[:60],
)
def test_a_line_that_cannot_be_read_is_counted_and_the_others_kept(
    tmp_path: Path, line: str
) -> None:
    event, skipped = _export(tmp_path, line + "\n" + GOOD)
    assert [i["name"] for i in event["inputs"]] == ["docs@1.2.0"]
    assert event["outputs"] == []
    assert "parent" not in event["run"]["facets"]
    assert skipped == {"lineage.jsonl": 1}


@pytest.mark.parametrize(
    "lineage",
    [
        "",
        GOOD + GOOD,
        # Edges with no place in a run event are read, not unreadable.
        '{"edge_type": "evaluated_by", "target": {"kind": "external"}}\n',
        '{"edge_type": "consumed", "target": {"kind": "external"}}\n',
    ],
)
def test_a_file_read_completely_reports_nothing(tmp_path: Path, lineage: str) -> None:
    assert _export(tmp_path, lineage)[1] == {}


def test_the_dataset_version_is_in_the_standard_facet(tmp_path: Path) -> None:
    (dataset,) = _export(tmp_path, GOOD)[0]["inputs"]
    # The name keeps the version, so a dataset a catalog already knows stays the same one.
    assert (dataset["namespace"], dataset["name"]) == ("local", "docs@1.2.0")
    assert dataset["facets"] == {
        "version": {
            "_producer": "https://novafabric.io",
            "_schemaURL": "https://openlineage.io/spec/facets/1-0-1/DatasetVersionDatasetFacet.json",
            "datasetVersion": "1.2.0",
        }
    }


@pytest.mark.parametrize(
    ("ref", "version"),
    [
        ("org@team/docs@2", "2"),
        ("train.parquet", None),
        ("docs@", None),
        ("@docs", None),
        # The "@" is part of an address, not of ``name@version``.
        ("s3://key@bucket/docs", None),
        ("@scope/docs", None),
    ],
)
def test_only_a_ref_with_a_version_gets_the_facet(
    tmp_path: Path, ref: str, version: str | None
) -> None:
    (dataset,) = _export(tmp_path, _consumed(asset_ref=ref, registry="local"))[0]["inputs"]
    assert dataset["name"] == ref
    assert dataset["facets"].get("version", {}).get("datasetVersion") == version


@pytest.mark.parametrize("command", ["5", "[a, 5]", "{a: b}", "text"])
def test_a_command_that_is_not_an_argument_list_still_exports(
    tmp_path: Path, command: str
) -> None:
    (tmp_path / "capsule.yaml").write_text(f"run_id: R2\ncommand: {command}\nexit_code: 0\n")
    odd = build_events_from_capsule(tmp_path)[1]
    (tmp_path / "capsule.yaml").write_text("run_id: R2\ncommand: []\nexit_code: 0\n")
    assert odd["job"] == build_events_from_capsule(tmp_path)[1]["job"]
