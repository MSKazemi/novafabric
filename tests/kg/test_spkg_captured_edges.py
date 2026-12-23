"""SPKG queries over lineage edges as ``nova capture`` writes them.

A captured endpoint has no ``ref``: its identity is ``run_id``, ``asset_ref`` or
``artifact_ref``. The graph store and the detector read ``ref`` only, so every run
was one node, every asset another, and each query answered "nothing".
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.kg.spkg.detect import StructuralAnomalyDetector, to_findings
from novafabric.kg.spkg.graph_store import cut_by_depth, entity_ids
from novafabric.kg.spkg.provo_mapping import read_lineage_edges
from novafabric.lineage._types import node_id_for
from novafabric.lineage._writer import LineageWriter
from novafabric.serve.app import create_app

runner = CliRunner()

_TOKEN = "test-token-spkg-captured"
_AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {_TOKEN}"}


def _capsule(path: Path) -> Path:
    """RUN1 consumed one asset, produced out.txt and replays RUN0."""
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(
        "run_id: RUN1\nreplay_of_run_id: RUN0\noutputs: [out.txt]\n", encoding="utf-8"
    )
    (path / "assets.jsonl").write_text(
        '{"asset_ref": "model@1", "registry": "local"}\n', encoding="utf-8"
    )
    writer = LineageWriter(path, "RUN1")
    writer.write(writer.infer())
    return path


def test_each_captured_endpoint_is_its_own_entity(tmp_path: Path) -> None:
    edges = read_lineage_edges(_capsule(tmp_path / "RUN1"))
    assert entity_ids(edges) == {
        node_id_for("run", "RUN1"),
        node_id_for("run", "RUN0"),
        node_id_for("asset", "local:model@1"),
        node_id_for("artifact", "artifact:RUN1:out.txt"),
    }


def test_findings_name_the_captured_entities(tmp_path: Path) -> None:
    edges = read_lineage_edges(_capsule(tmp_path / "RUN1"))
    findings = to_findings(StructuralAnomalyDetector().fit(edges).top_k(edges, k=3))
    run = node_id_for("run", "RUN1")
    assert {f["subject_ref"] for f in findings} == {
        f"spkg:edge:{run}->{node_id_for('asset', 'local:model@1')}",
        f"spkg:edge:{node_id_for('artifact', 'artifact:RUN1:out.txt')}->{run}",
        f"spkg:edge:{run}->{node_id_for('run', 'RUN0')}",
    }


def test_cut_by_depth_sees_an_edge_leading_out_of_the_answer() -> None:
    edges = [
        {"source": {"kind": "run", "ref": a}, "target": {"kind": "run", "ref": b}}
        for a, b in (("A", "B"), ("B", "C"))
    ]
    a, b, c = (node_id_for("run", x) for x in "ABC")
    assert cut_by_depth(edges, {a, b}, upstream=False) is True
    assert cut_by_depth(edges, {a, b, c}, upstream=False) is False
    assert cut_by_depth(edges, {c, b}, upstream=True) is True


def test_cli_queries_answer_about_a_captured_capsule(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    cap = str(_capsule(tmp_path / "RUN1"))
    r = runner.invoke(app, ["kg", "attack-path", cap, "--from", "run:RUN1",
                            "--to", "asset:local:model@1"])
    assert r.exit_code == 0, r.output
    assert "Attack path found" in r.output
    r = runner.invoke(app, ["kg", "blast-radius", cap, "--entity",
                            "asset:local:model@1", "--upstream"])
    assert r.exit_code == 0, r.output
    assert "RUN1" in r.output
    assert "partial result" not in r.output


def test_cli_says_when_the_depth_leaves_entities_out(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    cap = str(_capsule(tmp_path / "RUN1"))
    r = runner.invoke(app, ["kg", "blast-radius", cap, "--entity",
                            "artifact:artifact:RUN1:out.txt", "--max-depth", "1"])
    assert r.exit_code == 0, r.output
    assert "partial result" in r.output


def test_cli_does_not_read_an_unknown_entity_as_no_path(tmp_path: Path) -> None:
    cap = str(_capsule(tmp_path / "RUN1"))
    for args in (
        ["attack-path", cap, "--from", "run:NOSUCH", "--to", "run:RUN0"],
        ["blast-radius", cap, "--entity", "run:NOSUCH"],
    ):
        r = runner.invoke(app, ["kg", *args])
        assert r.exit_code == 0, r.output
        assert "is not in this capsule's lineage" in r.output
        assert "✓" not in r.output


@pytest.mark.parametrize(
    "args",
    [["attack-path", "--from", "run:a", "--to", "run:b"], ["blast-radius", "--entity", "run:a"]],
)
def test_cli_refuses_a_missing_capsule_and_a_depth_out_of_range(
    tmp_path: Path, args: list[str]
) -> None:
    command, *rest = args
    r = runner.invoke(app, ["kg", command, str(tmp_path / "nope"), *rest])
    assert r.exit_code == 2, r.output
    assert "not a capsule directory" in r.output
    for depth in ("0", "31"):
        r = runner.invoke(
            app, ["kg", command, str(tmp_path), *rest, "--max-depth", depth]
        )
        assert r.exit_code == 2, r.output


def test_api_queries_say_unknown_cut_and_out_of_range(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    cap = _capsule(tmp_path / "runs" / "RUN1")
    client = TestClient(
        create_app(
            capsule_dir=cap.parent, token=_TOKEN,
            db_path=tmp_path / "registry.db", static_dir=None,
        )
    )

    def post(route: str, **body: object) -> tuple[int, dict]:
        r = client.post(
            f"/api/kg/{route}", json={"capsule_path": str(cap), **body}, headers=_AUTH
        )
        return r.status_code, r.json()

    status, data = post("blast-radius", entity="artifact:artifact:RUN1:out.txt", max_depth=1)
    assert (status, data["entity_known"], data["truncated"], data["count"]) == (200, True, True, 1)
    status, data = post("blast-radius", entity="run:NOSUCH")
    assert (status, data["entity_known"], data["truncated"], data["count"]) == (200, False, False, 0)
    status, data = post("attack-path", from_entity="run:RUN1", to_entity="run:NOSUCH")
    assert (status, data["path_found"], data["unknown_entities"]) == (200, False, ["run:NOSUCH"])
    assert post("blast-radius", entity="run:RUN1", max_depth=31)[0] == 422
    assert post("attack-path", from_entity="run:RUN1", to_entity="run:RUN0",
                max_depth=0)[0] == 422


def test_a_non_object_artifact_ref_is_refused_by_line(tmp_path: Path) -> None:
    edge = {"source": {"kind": "artifact", "artifact_ref": "x"}, "target": {"kind": "run"}}
    (tmp_path / "lineage.jsonl").write_text(json.dumps(edge) + "\n", encoding="utf-8")
    with pytest.raises(Exception, match="line 1"):
        read_lineage_edges(tmp_path)
