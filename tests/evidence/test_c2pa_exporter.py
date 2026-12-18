"""Tests for C2PA manifest exporter — library + CLI (ADR-0074)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from _seal_capsule import seal_in_place
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.c2pa_exporter import C2PAManifestExporter, export_c2pa


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    d = tmp_path / "capsules" / "01HTEST000000000000000001"
    d.mkdir(parents=True)
    meta = {
        "schema_version": "0.1.0",
        "run_id": "01HTEST000000000000000001",
        "created_at": "2024-01-01T00:00:00.000000Z",
        "finished_at": "2024-01-01T00:00:10.000000Z",
        "status": "success",
        "command": ["python", "agent.py"],
        "capture_mode": "cli-wrapper",
        "novafabric_version": "0.32.0",
        "model_call_count": 2,
        "tool_call_count": 1,
    }
    (d / "capsule.yaml").write_text(yaml.dump(meta))
    (d / "model-calls.jsonl").write_text(
        json.dumps({"model": "gpt-4o", "provider": "openai", "prompt": "hi"}) + "\n"
    )
    return d


class TestC2PAManifestExporterLibrary:
    def test_returns_manifest_store_structure(self, capsule_dir: Path) -> None:
        exporter = C2PAManifestExporter()
        doc = exporter.build_manifest(capsule_dir)
        assert "manifests" in doc
        assert "active_manifest" in doc
        manifest_id = doc["active_manifest"]
        assert manifest_id in doc["manifests"]

    def test_ai_generated_assertion_present(self, capsule_dir: Path) -> None:
        doc = C2PAManifestExporter().build_manifest(capsule_dir)
        manifest = next(iter(doc["manifests"].values()))
        labels = [a["label"] for a in manifest["assertions"]]
        assert "c2pa.ai.generated" in labels
        ai_gen = next(a for a in manifest["assertions"] if a["label"] == "c2pa.ai.generated")
        assert ai_gen["data"]["value"] is True

    def test_model_identity_captured(self, capsule_dir: Path) -> None:
        doc = C2PAManifestExporter().build_manifest(capsule_dir)
        manifest = next(iter(doc["manifests"].values()))
        run_assertion = next(
            (a for a in manifest["assertions"] if a["label"] == "novafabric.run"), None
        )
        assert run_assertion is not None
        assert run_assertion["data"]["model"] == "gpt-4o"
        assert run_assertion["data"]["provider"] == "openai"

    def test_training_mining_not_included_by_default(self, capsule_dir: Path) -> None:
        doc = C2PAManifestExporter().build_manifest(capsule_dir)
        manifest = next(iter(doc["manifests"].values()))
        labels = [a["label"] for a in manifest["assertions"]]
        assert "c2pa.training-mining" not in labels

    def test_training_mining_opt_in(self, capsule_dir: Path) -> None:
        doc = C2PAManifestExporter(include_training_mining=True).build_manifest(capsule_dir)
        manifest = next(iter(doc["manifests"].values()))
        labels = [a["label"] for a in manifest["assertions"]]
        assert "c2pa.training-mining" in labels
        tm = next(a for a in manifest["assertions"] if a["label"] == "c2pa.training-mining")
        assert tm["data"]["use"] == "notAllowed"

    def test_missing_capsule_dir_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            C2PAManifestExporter().build_manifest(tmp_path / "nonexistent")

    def test_missing_capsule_yaml_raises(self, tmp_path: Path) -> None:
        d = tmp_path / "empty_capsule"
        d.mkdir()
        with pytest.raises(FileNotFoundError, match="capsule.yaml"):
            C2PAManifestExporter().build_manifest(d)

    def test_export_writes_json_file(self, capsule_dir: Path, tmp_path: Path) -> None:
        out = tmp_path / "manifest.json"
        result = export_c2pa(capsule_dir, out)
        assert result == out
        assert out.exists()
        doc = json.loads(out.read_text())
        assert "manifests" in doc

    def test_claim_generator_set(self, capsule_dir: Path) -> None:
        doc = C2PAManifestExporter().build_manifest(capsule_dir)
        manifest = next(iter(doc["manifests"].values()))
        assert "NovaFabric" in manifest["claim_generator"]

    def test_seal_ref_added_when_seal_dir_present(
        self, capsule_dir: Path, tmp_path: Path
    ) -> None:
        seal_in_place(capsule_dir, tmp_path / "seal-work")
        doc = C2PAManifestExporter().build_manifest(capsule_dir)
        manifest = next(iter(doc["manifests"].values()))
        labels = [a["label"] for a in manifest["assertions"]]
        assert "c2pa.digital-source-type" in labels


class TestExportC2PACli:
    def test_default_output(self, capsule_dir: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(app, ["export-c2pa", str(capsule_dir)])
        assert result.exit_code == 0, result.output
        out = capsule_dir / "c2pa-manifest.json"
        assert out.exists()
        doc = json.loads(out.read_text())
        assert "manifests" in doc

    def test_explicit_output(self, capsule_dir: Path, tmp_path: Path) -> None:
        out = tmp_path / "my.c2pa.json"
        runner = CliRunner()
        result = runner.invoke(app, ["export-c2pa", str(capsule_dir), "--output", str(out)])
        assert result.exit_code == 0, result.output
        assert out.exists()

    def test_training_mining_flag(self, capsule_dir: Path, tmp_path: Path) -> None:
        out = tmp_path / "tm.json"
        runner = CliRunner()
        result = runner.invoke(
            app, ["export-c2pa", str(capsule_dir), "--output", str(out), "--training-mining"]
        )
        assert result.exit_code == 0, result.output
        doc = json.loads(out.read_text())
        manifest = next(iter(doc["manifests"].values()))
        labels = [a["label"] for a in manifest["assertions"]]
        assert "c2pa.training-mining" in labels

    def test_missing_capsule_exits_1(self, tmp_path: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(app, ["export-c2pa", str(tmp_path / "ghost")])
        assert result.exit_code == 1

    def test_tsp_disclaimer_in_output(self, capsule_dir: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(app, ["export-c2pa", str(capsule_dir)])
        assert result.exit_code == 0
        assert "TSP" in result.output or "Trust Service" in result.output


class TestExportC2PANeverWritesThroughALink:
    """The default output is inside the capsule, where anyone who wrote the capsule
    could have planted a link at ``c2pa-manifest.json``."""

    ORIGINAL = "OUTSIDE-ORIGINAL\n"

    def _outside(self, tmp_path: Path) -> Path:
        path = tmp_path / "outside.txt"
        path.write_text(self.ORIGINAL)
        return path

    def test_default_output_replaces_a_planted_symlink(
        self, capsule_dir: Path, tmp_path: Path
    ) -> None:
        outside = self._outside(tmp_path)
        (capsule_dir / "c2pa-manifest.json").symlink_to(outside)
        result = CliRunner().invoke(app, ["export-c2pa", str(capsule_dir)])
        assert result.exit_code == 0, result.output
        assert outside.read_text() == self.ORIGINAL
        out = capsule_dir / "c2pa-manifest.json"
        assert not out.is_symlink()
        assert "manifests" in json.loads(out.read_text())

    def test_default_output_replaces_a_planted_hard_link(
        self, capsule_dir: Path, tmp_path: Path
    ) -> None:
        import os

        outside = self._outside(tmp_path)
        os.link(outside, capsule_dir / "c2pa-manifest.json")
        result = CliRunner().invoke(app, ["export-c2pa", str(capsule_dir)])
        assert result.exit_code == 0, result.output
        assert outside.read_text() == self.ORIGINAL

    def test_output_inside_the_capsule_through_a_linked_dir_is_refused(
        self, capsule_dir: Path, tmp_path: Path
    ) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (capsule_dir / "outputs").symlink_to(elsewhere, target_is_directory=True)
        out = capsule_dir / "outputs" / "c2pa.json"
        result = CliRunner().invoke(app, ["export-c2pa", str(capsule_dir), "-o", str(out)])
        assert result.exit_code == 1, result.output
        assert list(elsewhere.iterdir()) == []

    def test_explicit_output_outside_the_capsule_refuses_a_symlink(
        self, capsule_dir: Path, tmp_path: Path
    ) -> None:
        outside = self._outside(tmp_path)
        link = tmp_path / "manifest.json"
        link.symlink_to(outside)
        result = CliRunner().invoke(app, ["export-c2pa", str(capsule_dir), "-o", str(link)])
        assert result.exit_code == 1, result.output
        assert "symlink" in result.output
        assert outside.read_text() == self.ORIGINAL

    def test_library_export_refuses_a_symlinked_output(
        self, capsule_dir: Path, tmp_path: Path
    ) -> None:
        from novafabric._capsule_fs import CapsuleLinkError

        outside = self._outside(tmp_path)
        link = tmp_path / "manifest.json"
        link.symlink_to(outside)
        with pytest.raises(CapsuleLinkError):
            export_c2pa(capsule_dir, link)
        assert outside.read_text() == self.ORIGINAL


def test_claim_generator_is_the_installed_novafabric_version(capsule_dir: Path) -> None:
    """L6: the generator is the NovaFabric that built the manifest, not a stale constant.

    The capsule's own ``novafabric_version`` (the capturing release) stays in the
    ``novafabric.capsule`` assertion; ``claim_generator`` names the exporter.
    """
    import novafabric

    doc = C2PAManifestExporter().build_manifest(capsule_dir)
    entry = doc["manifests"][doc["active_manifest"]]
    assert entry["claim_generator"] == f"NovaFabric/{novafabric.__version__}"
    assert entry["claim_generator_info"] == [
        {"name": "NovaFabric", "version": novafabric.__version__}
    ]
    assert "0.32.0" not in entry["claim_generator"]
