"""Commands that read a capsule must not report success on one they cannot read."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_BAD = ["missing", "empty", "damaged"]


def _bad_capsule(tmp_path: Path, kind: str) -> Path:
    capsule = tmp_path / kind
    if kind != "missing":
        capsule.mkdir()
    if kind == "damaged":
        (capsule / "capsule.yaml").write_bytes(b"\xff\xfe{{{")
    return capsule


def _assert_refused(args: list[str]) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception


@pytest.mark.parametrize("kind", _BAD)
def test_energy_attest_writes_nothing(tmp_path: Path, kind: str) -> None:
    capsule = _bad_capsule(tmp_path, kind)
    out = tmp_path / "out.jsonl"
    _assert_refused(["energy", "attest", str(capsule), "-o", str(out)])
    _assert_refused(["energy", "attest", str(capsule)])
    assert not out.exists()
    assert not (capsule / "energy-receipts.jsonl").exists()


@pytest.mark.parametrize("kind", _BAD)
def test_kg_build_provenance_writes_nothing(tmp_path: Path, kind: str) -> None:
    pytest.importorskip("rdflib")
    pytest.importorskip("pyshacl")
    out = tmp_path / "prov.ttl"
    _assert_refused(
        ["kg", "build-provenance", str(_bad_capsule(tmp_path, kind)), "-o", str(out)]
    )
    assert not out.exists()


@pytest.mark.parametrize("kind", ["missing", "damaged"])
def test_kg_detect_refuses_target_and_baseline(tmp_path: Path, kind: str) -> None:
    bad = str(_bad_capsule(tmp_path, kind))
    _assert_refused(["kg", "detect", bad])
    target = tmp_path / "target"
    target.mkdir()
    (target / "lineage.jsonl").write_text('{"edge_type": "produces"}\n', encoding="utf-8")
    _assert_refused(["kg", "detect", str(target), "--baseline", bad])


@pytest.mark.parametrize("kind", ["empty", "damaged"])
def test_kg_build_writes_no_graph(tmp_path: Path, kind: str) -> None:
    pytest.importorskip("kuzu")
    pytest.importorskip("rdflib")
    graph = tmp_path / "spkg.kuzu"
    _assert_refused(
        ["kg", "build", str(_bad_capsule(tmp_path, kind)), "--path", str(graph)]
    )
    assert not graph.exists()


@pytest.mark.parametrize("kind", ["empty", "damaged"])
def test_eval_checks_do_not_pass(tmp_path: Path, kind: str) -> None:
    capsule = str(_bad_capsule(tmp_path, kind))
    _assert_refused(["eval", "contamination-check", capsule])
    if kind == "damaged":  # a bare directory reports "No human scores"
        _assert_refused(["eval", "inter-rater", "--capsule", capsule])


def test_readable_capsule_with_nothing_to_report_still_passes(tmp_path: Path) -> None:
    capsule = tmp_path / "ok"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r1\n", encoding="utf-8")
    for args in (
        ["energy", "attest", str(capsule)],
        ["kg", "detect", str(capsule)],
        ["eval", "contamination-check", str(capsule)],
        ["eval", "inter-rater", "--capsule", str(capsule)],
    ):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
