"""Lineage refs that must not read as empty, and exports that must not lose or cut silently."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.serve.app import create_app
from novafabric.supplychain.dataset_card import DatasetCardError, transforms_from_capsule

runner = CliRunner()
ASOF = "2999-01-01T00:00:00Z"
TOKEN = "lineage-refs-test-token"


def _edge(source: str, target: str, edge_type: str = "depends_on") -> LineageEdge:
    return LineageEdge(
        edge_type=edge_type,
        source={"kind": "asset", "registry": "local", "asset_ref": source},
        target={"kind": "asset", "registry": "local", "asset_ref": target},
        confidence="observed",
        capsule_run_id="cap-x",
    )


def _seed_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``m@v1`` -> ``d@v1`` -> ``raw@v1`` in the local registry."""
    db = tmp_path / "registry.db"
    store = LineageStore(db_path=db)
    store.insert_edge(_edge("m@v1", "d@v1"))
    store.insert_edge(_edge("d@v1", "raw@v1"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))


def test_time_travel_resolves_a_bare_asset_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_chain(tmp_path, monkeypatch)

    result = runner.invoke(
        app, ["lineage", "time-travel", "m@v1", "--asof", ASOF, "--output", "json"]
    )

    assert result.exit_code == 0, result.output
    assert [row["source_ref"] for row in json.loads(result.stdout)] == ["local:m@v1"]


def test_time_travel_refuses_an_unknown_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_chain(tmp_path, monkeypatch)

    result = runner.invoke(app, ["lineage", "time-travel", "nope@v1", "--asof", ASOF])

    assert result.exit_code == 1, result.output
    assert "Unknown ref" in result.output


def test_export_graph_resolves_a_bare_asset_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_chain(tmp_path, monkeypatch)

    result = runner.invoke(app, ["lineage", "export-graph", "--ref", "m@v1"])

    assert result.exit_code == 0, result.output
    assert "local:raw@v1" in result.stdout
    assert "partial result" not in result.stderr


@pytest.mark.parametrize("ref", ["m@v1", "raw@v1"])  # cut upstream, cut downstream
def test_export_graph_warns_when_depth_cuts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ref: str
) -> None:
    _seed_chain(tmp_path, monkeypatch)

    result = runner.invoke(app, ["lineage", "export-graph", "--ref", ref, "--depth", "1"])

    assert result.exit_code == 0, result.output
    assert "partial result" in result.stderr
    assert "partial result" not in result.stdout  # stdout stays valid GraphML


@pytest.mark.parametrize(
    ("edge_type", "source_kind", "target_kind", "predicate"),
    [
        ("consumed", "run", "asset", "prov:used"),
        ("produced_by", "artifact", "run", "prov:wasGeneratedBy"),
        ("replayed_from", "run", "run", "prov:wasInformedBy"),
        ("derived_from", "dataset", "dataset", "prov:wasDerivedFrom"),
        ("depends_on", "asset", "asset", "prov:wasDerivedFrom"),
        ("evaluated_by", "asset", "run", "nf:relatedTo"),  # no PROV relation for it
    ],
)
def test_prov_o_keeps_the_relation_of_each_edge_type(
    edge_type: str, source_kind: str, target_kind: str, predicate: str
) -> None:
    pytest.importorskip("rdflib")
    from novafabric.kg.spkg import ontology
    from novafabric.kg.spkg.provo_mapping import lineage_edge_to_provo

    graph = lineage_edge_to_provo(
        {
            "edge_type": edge_type,
            "source": {"kind": source_kind, "node_id": "src"},
            "target": {"kind": target_kind, "node_id": "dst"},
            "capsule_run_id": "cap-x",
        }
    )

    prefix, name = predicate.split(":")
    wanted = {"prov": ontology.PROV, "nf": ontology.NF}[prefix] + name
    pairs = [(str(s), str(o)) for s, p, o in graph if str(p) == wanted]
    assert pairs == [(f"{ontology.NF}node/src", f"{ontology.NF}node/dst")]


def _lineage_text(tail: str) -> str:
    """One schema-valid record holding a raw U+2028 inside a string, as the writer keeps it."""
    record = _edge("m\u2028x@v1", "d@v1", edge_type="consumed").as_dict()
    return json.dumps(record, ensure_ascii=False) + "\n" + tail


@pytest.mark.parametrize(("tail", "bad"), [("", []), ("{torn\n", ["lineage.jsonl line 2"])])
def test_validate_cli_and_api_split_lineage_on_newline_only(
    tmp_path: Path, tail: str, bad: list[str]
) -> None:
    capsule = tmp_path / "runs" / "r1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: r1\n", encoding="utf-8")
    (capsule / "lineage.jsonl").write_text(_lineage_text(tail), encoding="utf-8")

    cli = runner.invoke(app, ["validate", str(capsule)])
    api = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=None, static_dir=None)
    with TestClient(api) as client:
        response = client.post(
            "/api/runs/r1/validate",
            headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
        )

    assert response.status_code == 200, response.text
    api_lines = [e for e in response.json()["errors"] if e.startswith("lineage.jsonl")]
    assert [e.split(":")[0] for e in api_lines] == bad
    assert cli.output.count("lineage.jsonl line") == len(bad), cli.output


def test_dataset_card_reads_a_record_holding_u2028(tmp_path: Path) -> None:
    (tmp_path / "lineage.jsonl").write_text(_lineage_text(""), encoding="utf-8")

    assert len(transforms_from_capsule(tmp_path, require_every_line=True)) == 1


def test_dataset_card_still_refuses_a_torn_line(tmp_path: Path) -> None:
    (tmp_path / "lineage.jsonl").write_text(_lineage_text("{torn\n"), encoding="utf-8")

    with pytest.raises(DatasetCardError, match="first: line 2"):
        transforms_from_capsule(tmp_path, require_every_line=True)
