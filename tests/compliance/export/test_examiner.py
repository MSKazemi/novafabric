# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Tests for examiner-mode evidence exporters (BagIt, PCCP, ISO42001)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.compliance.export.examiner import (
    BagItExporter,
    ISO42001Exporter,
    NoCapsulesInPeriodError,
    PCCPExporter,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

CAPSULE_ID = "run-test-abc123"
runner = CliRunner()


@pytest.fixture()
def capsule_dir(tmp_path: Path) -> Path:
    """Minimal capsule directory with capsule.yaml and a payload file."""
    d = tmp_path / CAPSULE_ID
    d.mkdir()
    manifest = {
        "run_id": CAPSULE_ID,
        "schema_version": "1.0.0",
        "asset_name": "my-agent",
        "model_id": "gpt-4o",
        "created_at": "2026-03-01T10:00:00Z",
        "eval_results": [
            {"suite_name": "nova-smoke-v1", "score": 0.95, "threshold": 0.90}
        ],
    }
    (d / "capsule.yaml").write_text(yaml.dump(manifest))
    (d / "capsule-manifest.json").write_bytes(json.dumps(manifest).encode())
    (d / "redaction-proof.json").write_text("{}")
    return d


@pytest.fixture()
def proposed_capsule_dir(tmp_path: Path) -> Path:
    """Second capsule directory for PCCP comparison."""
    d = tmp_path / "run-proposed-xyz"
    d.mkdir()
    manifest = {
        "run_id": "run-proposed-xyz",
        "schema_version": "1.0.0",
        "asset_name": "my-agent",
        "model_id": "gpt-4o-mini",
        "created_at": "2026-04-01T10:00:00Z",
        "eval_results": [
            {"suite_name": "nova-smoke-v1", "score": 0.97, "threshold": 0.90}
        ],
    }
    (d / "capsule.yaml").write_text(yaml.dump(manifest))
    return d


# ---------------------------------------------------------------------------
# BagItExporter tests
# ---------------------------------------------------------------------------


class TestBagItExporter:
    def test_creates_zip_file(self, tmp_path: Path, capsule_dir: Path) -> None:
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags")

        assert bag_path.exists()
        assert bag_path.suffix == ".zip"
        assert CAPSULE_ID in bag_path.name

    def test_bagit_txt_present_with_correct_content(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags")

        with zipfile.ZipFile(bag_path) as zf:
            bagit_content = zf.read(f"{CAPSULE_ID}/bagit.txt").decode()

        assert "BagIt-Version: 1.0" in bagit_content
        assert "Tag-File-Character-Encoding: UTF-8" in bagit_content

    def test_bag_info_txt_present_with_metadata(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags", contact_email="test@example.com")

        with zipfile.ZipFile(bag_path) as zf:
            info_content = zf.read(f"{CAPSULE_ID}/bag-info.txt").decode()

        assert "Bag-Software-Agent: novafabric" in info_content
        assert f"External-Identifier: {CAPSULE_ID}" in info_content
        assert "Source-Organization: NovaFabric" in info_content
        assert "Bagging-Date:" in info_content
        assert "Contact-Email: test@example.com" in info_content

    def test_manifest_sha256_txt_present(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags")

        with zipfile.ZipFile(bag_path) as zf:
            names = zf.namelist()

        assert f"{CAPSULE_ID}/manifest-sha256.txt" in names

    def test_manifest_checksums_are_correct(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags")

        with zipfile.ZipFile(bag_path) as zf:
            manifest_content = zf.read(f"{CAPSULE_ID}/manifest-sha256.txt").decode()
            # Verify each checksum in the manifest against the actual data/ entry
            for line in manifest_content.strip().splitlines():
                if not line.strip():
                    continue
                checksum, filename = line.split("  ", 1)
                assert filename.startswith("data/")  # relative to the bag, RFC 8493
                actual_bytes = zf.read(f"{CAPSULE_ID}/{filename}")
                actual_sha256 = hashlib.sha256(actual_bytes).hexdigest()
                assert actual_sha256 == checksum, (
                    f"Checksum mismatch for {filename}: "
                    f"expected {checksum}, got {actual_sha256}"
                )

    def test_tagmanifest_sha256_txt_present(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags")

        with zipfile.ZipFile(bag_path) as zf:
            names = zf.namelist()

        assert f"{CAPSULE_ID}/tagmanifest-sha256.txt" in names

    def test_verify_sh_present(self, tmp_path: Path, capsule_dir: Path) -> None:
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags")

        with zipfile.ZipFile(bag_path) as zf:
            names = zf.namelist()
            verify_content = zf.read(f"{CAPSULE_ID}/verify.sh").decode()

        assert f"{CAPSULE_ID}/verify.sh" in names
        assert "sha256sum" in verify_content
        assert "manifest-sha256.txt" in verify_content

    def test_verify_sh_is_executable_in_zip(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags")

        with zipfile.ZipFile(bag_path) as zf:
            info = zf.getinfo(f"{CAPSULE_ID}/verify.sh")
            # External attributes store Unix permissions in the high 16 bits
            unix_perms = (info.external_attr >> 16) & 0o777
        # Must be executable by owner
        assert unix_perms & stat.S_IXUSR, f"verify.sh not executable: mode={oct(unix_perms)}"

    def test_data_directory_contains_payload(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags")

        with zipfile.ZipFile(bag_path) as zf:
            data_entries = [n for n in zf.namelist() if f"{CAPSULE_ID}/data/" in n]

        # capsule.yaml or capsule-manifest.json should appear in data/
        assert len(data_entries) >= 1

    def test_audit_report_excluded_when_flag_false(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        # Create an audit-report.json
        (capsule_dir / "audit-report.json").write_text('{"report": "ok"}')

        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags", include_audit_report=False)

        with zipfile.ZipFile(bag_path) as zf:
            names = zf.namelist()

        assert not any("audit-report.json" in n for n in names)

    def test_audit_report_included_when_present(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        (capsule_dir / "audit-report.json").write_text('{"report": "ok"}')

        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=tmp_path / "bags", include_audit_report=True)

        with zipfile.ZipFile(bag_path) as zf:
            names = zf.namelist()

        assert any("audit-report.json" in n for n in names)

    def test_output_dir_created_if_absent(self, tmp_path: Path, capsule_dir: Path) -> None:
        new_dir = tmp_path / "deep" / "nested" / "bags"
        exporter = BagItExporter(capsule_id=CAPSULE_ID, data_dir=capsule_dir)
        bag_path = exporter.export(output_dir=new_dir)

        assert bag_path.exists()


# ---------------------------------------------------------------------------
# PCCPExporter tests
# ---------------------------------------------------------------------------


class TestPCCPExporter:
    def test_creates_json_file(
        self, tmp_path: Path, capsule_dir: Path, proposed_capsule_dir: Path
    ) -> None:
        exporter = PCCPExporter(
            baseline_capsule_id=CAPSULE_ID,
            proposed_capsule_id="run-proposed-xyz",
            data_dir=capsule_dir.parent,
        )
        out = exporter.export(output_path=tmp_path / "pccp.json")

        assert out.exists()
        data = json.loads(out.read_text())
        assert data["pccp_version"] == "1.0"

    def test_three_sections_present(
        self, tmp_path: Path, capsule_dir: Path, proposed_capsule_dir: Path
    ) -> None:
        exporter = PCCPExporter(
            baseline_capsule_id=CAPSULE_ID,
            proposed_capsule_id="run-proposed-xyz",
            data_dir=capsule_dir.parent,
        )
        out = exporter.export(output_path=tmp_path / "pccp.json")
        data = json.loads(out.read_text())

        assert "section_1_description_of_modifications" in data
        assert "section_2_modification_protocol" in data
        assert "section_3_impact_assessment" in data

    def test_section1_includes_capsule_ids(
        self, tmp_path: Path, capsule_dir: Path, proposed_capsule_dir: Path
    ) -> None:
        exporter = PCCPExporter(
            baseline_capsule_id=CAPSULE_ID,
            proposed_capsule_id="run-proposed-xyz",
            data_dir=capsule_dir.parent,
        )
        out = exporter.export(output_path=tmp_path / "pccp.json")
        data = json.loads(out.read_text())

        s1 = data["section_1_description_of_modifications"]
        assert s1["baseline_capsule"] == CAPSULE_ID
        assert s1["proposed_capsule"] == "run-proposed-xyz"
        assert "modification_summary" in s1

    def test_section2_has_testing_approach(
        self, tmp_path: Path, capsule_dir: Path, proposed_capsule_dir: Path
    ) -> None:
        exporter = PCCPExporter(
            baseline_capsule_id=CAPSULE_ID,
            proposed_capsule_id="run-proposed-xyz",
            data_dir=capsule_dir.parent,
        )
        out = exporter.export(output_path=tmp_path / "pccp.json")
        data = json.loads(out.read_text())

        s2 = data["section_2_modification_protocol"]
        assert "testing_approach" in s2
        assert "performance_metrics" in s2
        assert "acceptance_criteria" in s2

    def test_section3_has_risk_controls(
        self, tmp_path: Path, capsule_dir: Path, proposed_capsule_dir: Path
    ) -> None:
        exporter = PCCPExporter(
            baseline_capsule_id=CAPSULE_ID,
            proposed_capsule_id="run-proposed-xyz",
            data_dir=capsule_dir.parent,
        )
        out = exporter.export(output_path=tmp_path / "pccp.json")
        data = json.loads(out.read_text())

        s3 = data["section_3_impact_assessment"]
        assert "risk_controls" in s3
        assert isinstance(s3["risk_controls"], list)
        # Unsealed fixtures: nothing verified is asserted; the rest awaits the operator.
        assert s3["risk_controls"] == []
        assert s3["risk_controls_to_confirm"]

    def test_context_field_present(
        self, tmp_path: Path, capsule_dir: Path, proposed_capsule_dir: Path
    ) -> None:
        exporter = PCCPExporter(
            baseline_capsule_id=CAPSULE_ID,
            proposed_capsule_id="run-proposed-xyz",
            data_dir=capsule_dir.parent,
        )
        out = exporter.export(output_path=tmp_path / "pccp.json")
        data = json.loads(out.read_text())

        assert "@context" in data
        assert "pccp" in data["@context"]

    def test_generated_at_is_iso8601(
        self, tmp_path: Path, capsule_dir: Path, proposed_capsule_dir: Path
    ) -> None:
        exporter = PCCPExporter(
            baseline_capsule_id=CAPSULE_ID,
            proposed_capsule_id="run-proposed-xyz",
            data_dir=capsule_dir.parent,
        )
        out = exporter.export(output_path=tmp_path / "pccp.json")
        data = json.loads(out.read_text())

        # Should parse as ISO 8601
        datetime.fromisoformat(data["generated_at"].replace("Z", "+00:00"))

    def test_performance_metrics_from_eval_results(
        self, tmp_path: Path, capsule_dir: Path, proposed_capsule_dir: Path
    ) -> None:
        exporter = PCCPExporter(
            baseline_capsule_id=CAPSULE_ID,
            proposed_capsule_id="run-proposed-xyz",
            data_dir=capsule_dir.parent,
        )
        out = exporter.export(output_path=tmp_path / "pccp.json")
        data = json.loads(out.read_text())

        metrics = data["section_2_modification_protocol"]["performance_metrics"]
        assert isinstance(metrics, list)
        # proposed_capsule_dir has nova-smoke-v1 eval result
        assert any(m.get("suite") == "nova-smoke-v1" for m in metrics)


def _manifest_only_capsule(data_dir: Path, run_id: str, **fields: str) -> None:
    (data_dir / run_id).mkdir(parents=True)
    (data_dir / run_id / "capsule.yaml").write_text(yaml.dump({"run_id": run_id, **fields}))


@pytest.mark.parametrize("missing", ["baseline", "proposed"])
def test_pccp_refuses_a_capsule_that_is_not_there(tmp_path: Path, missing: str) -> None:
    data_dir = tmp_path / "caps"
    _manifest_only_capsule(data_dir, "run-a", model_id="m1")
    ids = {"baseline": "run-a", "proposed": "run-a", missing: "run-typo"}
    out = tmp_path / "out" / "pccp.json"

    with pytest.raises(FileNotFoundError, match="run-typo"):
        PCCPExporter(ids["baseline"], ids["proposed"], data_dir).export(out)

    assert not out.parent.exists()


def test_pccp_cli_refuses_a_capsule_that_is_not_there(tmp_path: Path) -> None:
    from novafabric.cli.main import app

    data_dir = tmp_path / "caps"
    data_dir.mkdir()
    out = tmp_path / "pccp.json"
    result = runner.invoke(
        app,
        [
            "export-examiner",
            "pccp",
            "--baseline", "run-typo",
            "--proposed", "run-typo-2",
            "--output", str(out),
            "--data-dir", str(data_dir),
        ],
    )
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert not out.exists()


@pytest.mark.parametrize(
    ("baseline", "proposed", "expected"),
    [
        ({}, {}, "baseline or proposed"),
        ({}, {"model_id": "m2"}, "the baseline capsule"),
        ({"model_id": "m1"}, {}, "the proposed capsule"),
    ],
)
def test_pccp_states_no_model_change_it_cannot_see(
    tmp_path: Path, baseline: dict[str, str], proposed: dict[str, str], expected: str
) -> None:
    data_dir = tmp_path / "caps"
    _manifest_only_capsule(data_dir, "run-a", **baseline)
    _manifest_only_capsule(data_dir, "run-b", **proposed)

    out = PCCPExporter("run-a", "run-b", data_dir).export(tmp_path / "pccp.json")
    data = json.loads(out.read_text())

    summary = data["section_1_description_of_modifications"]["modification_summary"]
    assert expected in summary
    assert "does not state whether the model changed" in summary
    assert "unknown" not in summary
    assert "No diff report is attached" in data["section_3_impact_assessment"]["safety_impact"]


def test_pccp_capsule_data_dir_stands_only_for_its_own_id(tmp_path: Path) -> None:
    """A mistyped id read the data-dir capsule and compared it with itself."""
    data_dir = tmp_path / "caps"
    _manifest_only_capsule(data_dir, "run-a", model_id="m1")
    out = tmp_path / "out" / "pccp.json"

    with pytest.raises(FileNotFoundError, match="run-typo"):
        PCCPExporter("run-a", "run-typo", data_dir / "run-a").export(out)

    assert not out.parent.exists()


def test_bagit_refuses_an_id_the_directory_does_not_hold(tmp_path: Path) -> None:
    _manifest_only_capsule(tmp_path / "caps", "run-a")
    out = tmp_path / "bags"

    with pytest.raises(ValueError, match="holds run run-a"):
        BagItExporter("run-typo", tmp_path / "caps" / "run-a").export(out)

    assert not out.exists()


def test_bagit_refuses_a_directory_without_a_manifest(tmp_path: Path) -> None:
    """A capsules root used to be bagged whole under one run's id."""
    _manifest_only_capsule(tmp_path / "caps", "run-a")
    out = tmp_path / "bags"

    with pytest.raises(ValueError, match="no capsule manifest"):
        BagItExporter("run-a", tmp_path / "caps").export(out)

    assert not out.exists()


@pytest.mark.parametrize(
    ("dir_name", "capsule_id"), [("renamed", "run-a"), ("run-a-copy", "run-a-copy")]
)
def test_bagit_accepts_the_run_id_or_the_directory_name(
    tmp_path: Path, dir_name: str, capsule_id: str
) -> None:
    cap = tmp_path / dir_name
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: run-a\n")
    (cap / "redaction-proof.json").write_text("{}")

    assert BagItExporter(capsule_id, cap).export(tmp_path / "bags").exists()


def test_pccp_checks_the_seal_when_data_dir_is_the_capsule(tmp_path: Path) -> None:
    """The manifest came from data_dir but the seal was looked for in data_dir/<id>."""
    from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError

    from .test_seal_invalid_is_refused import _damage, _sealed_capsule

    cap = _sealed_capsule(tmp_path, "one")
    exporter = PCCPExporter("r-one", "r-one", cap)
    data = json.loads(exporter.export(tmp_path / "pccp.json").read_text())
    assert data["section_3_impact_assessment"]["risk_controls"] == ["NovaSeal signing"]

    _damage(cap, "edit-stream", tmp_path)
    out = tmp_path / "out" / "pccp.json"
    with pytest.raises(CapsuleSealInvalidError):
        exporter.export(out)
    assert not out.parent.exists()


# ---------------------------------------------------------------------------
# ISO42001Exporter tests
# ---------------------------------------------------------------------------


class TestISO42001Exporter:
    def test_creates_zip_file(self, tmp_path: Path, capsule_dir: Path) -> None:
        exporter = ISO42001Exporter(
            data_dir=capsule_dir.parent,
            period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
            period_end=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        out = exporter.export(output_path=tmp_path / "iso42001-package.zip")

        assert out.exists()
        assert zipfile.is_zipfile(out)

    def test_zip_contains_required_files(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = ISO42001Exporter(
            data_dir=capsule_dir.parent,
            period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
            period_end=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        out = exporter.export(output_path=tmp_path / "iso42001-package.zip")

        with zipfile.ZipFile(out) as zf:
            names = zf.namelist()

        assert "iso42001-evidence.json" in names
        assert "control-narratives.json" in names
        assert "capsule-index.json" in names
        assert "README.txt" in names

    def test_evidence_json_has_correct_standard(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = ISO42001Exporter(
            data_dir=capsule_dir.parent,
            period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
            period_end=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        out = exporter.export(output_path=tmp_path / "iso42001-package.zip")

        with zipfile.ZipFile(out) as zf:
            evidence = json.loads(zf.read("iso42001-evidence.json"))

        assert evidence["standard"] == "ISO/IEC 42001:2023"

    def test_controls_filter(self, tmp_path: Path, capsule_dir: Path) -> None:
        exporter = ISO42001Exporter(
            data_dir=capsule_dir.parent,
            period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
            period_end=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        out = exporter.export(
            output_path=tmp_path / "iso42001-filtered.zip",
            controls=["6.1", "8.1"],
        )

        with zipfile.ZipFile(out) as zf:
            evidence = json.loads(zf.read("iso42001-evidence.json"))

        assert set(evidence["controls"].keys()) == {"6.1", "8.1"}

    def test_capsule_index_includes_period_capsule(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = ISO42001Exporter(
            data_dir=capsule_dir.parent,
            period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
            period_end=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        out = exporter.export(output_path=tmp_path / "iso42001-package.zip")

        with zipfile.ZipFile(out) as zf:
            index = json.loads(zf.read("capsule-index.json"))

        # capsule_dir has created_at 2026-03-01 — within period
        run_ids = [entry["run_id"] for entry in index]
        assert CAPSULE_ID in run_ids

    def test_capsule_index_excludes_out_of_period(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = ISO42001Exporter(
            data_dir=capsule_dir.parent,
            period_start=datetime(2027, 1, 1, tzinfo=timezone.utc),
            period_end=datetime(2027, 12, 31, tzinfo=timezone.utc),
        )
        # capsule created_at 2026-03-01 is outside the 2027 window, the only capsule
        with pytest.raises(NoCapsulesInPeriodError):
            exporter.export(output_path=tmp_path / "iso42001-empty.zip")
        assert not (tmp_path / "iso42001-empty.zip").exists()

    def test_audit_period_in_evidence_json(
        self, tmp_path: Path, capsule_dir: Path
    ) -> None:
        exporter = ISO42001Exporter(
            data_dir=capsule_dir.parent,
            period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
            period_end=datetime(2026, 6, 30, tzinfo=timezone.utc),
        )
        out = exporter.export(output_path=tmp_path / "iso42001-package.zip")

        with zipfile.ZipFile(out) as zf:
            evidence = json.loads(zf.read("iso42001-evidence.json"))

        assert "audit_period" in evidence
        assert "2026-01-01" in evidence["audit_period"]["start"]
        assert "2026-06-30" in evidence["audit_period"]["end"]

    @pytest.mark.parametrize(
        ("created_at", "included"),
        [
            ("2026-06-30T00:00:00Z", True),
            ("2026-06-30T23:59:59Z", True),
            ("2026-07-01T00:00:00Z", False),
        ],
    )
    def test_the_end_date_is_inside_the_period(
        self, tmp_path: Path, created_at: str, included: bool
    ) -> None:
        data_dir = tmp_path / "caps"
        _manifest_only_capsule(data_dir, "run-end", created_at=created_at)
        exporter = ISO42001Exporter(
            data_dir=data_dir,
            period_start=datetime(2026, 6, 30, tzinfo=timezone.utc),
            period_end=datetime(2026, 6, 30, tzinfo=timezone.utc),
        )
        if not included:
            with pytest.raises(NoCapsulesInPeriodError):
                exporter.export(output_path=tmp_path / "iso.zip")
            return
        out = exporter.export(output_path=tmp_path / "iso.zip")

        with zipfile.ZipFile(out) as zf:
            index = json.loads(zf.read("capsule-index.json"))

        assert [e["run_id"] for e in index] == ["run-end"]

    def test_empty_data_dir_is_refused(self, tmp_path: Path) -> None:
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()

        exporter = ISO42001Exporter(
            data_dir=empty_dir,
            period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
            period_end=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        with pytest.raises(NoCapsulesInPeriodError):
            exporter.export(output_path=tmp_path / "iso42001-empty.zip")
        assert not (tmp_path / "iso42001-empty.zip").exists()


# ---------------------------------------------------------------------------
# CLI smoke tests
# ---------------------------------------------------------------------------


class TestCLISmoke:
    def test_help_bagit(self) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(app, ["export-examiner", "bagit", "--help"])
        assert result.exit_code == 0
        assert "BagIt" in result.output or "bagit" in result.output.lower()

    def test_help_pccp(self) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(app, ["export-examiner", "pccp", "--help"])
        assert result.exit_code == 0
        assert "PCCP" in result.output or "pccp" in result.output.lower()

    def test_help_iso42001(self) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(app, ["export-examiner", "iso42001", "--help"])
        assert result.exit_code == 0
        assert "ISO" in result.output or "iso42001" in result.output.lower()

    def test_help_export_examiner(self) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(app, ["export-examiner", "--help"])
        assert result.exit_code == 0

    def test_bagit_cli_creates_file(self, tmp_path: Path, capsule_dir: Path) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(
            app,
            [
                "export-examiner",
                "bagit",
                CAPSULE_ID,
                "--output-dir", str(tmp_path / "bags"),
                "--data-dir", str(capsule_dir),
            ],
        )
        assert result.exit_code == 0, result.output
        assert (tmp_path / "bags" / f"{CAPSULE_ID}-bag.zip").exists()

    def test_pccp_cli_creates_file(
        self, tmp_path: Path, capsule_dir: Path, proposed_capsule_dir: Path
    ) -> None:
        from novafabric.cli.main import app

        out = tmp_path / "pccp.json"
        result = runner.invoke(
            app,
            [
                "export-examiner",
                "pccp",
                "--baseline", CAPSULE_ID,
                "--proposed", "run-proposed-xyz",
                "--output", str(out),
                "--data-dir", str(capsule_dir.parent),
            ],
        )
        assert result.exit_code == 0, result.output
        assert out.exists()

    def test_iso42001_cli_creates_file(self, tmp_path: Path, capsule_dir: Path) -> None:
        from novafabric.cli.main import app

        out = tmp_path / "iso42001-pkg.zip"
        result = runner.invoke(
            app,
            [
                "export-examiner",
                "iso42001",
                "--output", str(out),
                "--data-dir", str(capsule_dir.parent),
                "--period", "2026-01-01/2026-12-31",
            ],
        )
        assert result.exit_code == 0, result.output
        assert out.exists()

    def test_iso42001_cli_invalid_period(self, tmp_path: Path, capsule_dir: Path) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(
            app,
            [
                "export-examiner",
                "iso42001",
                "--output", str(tmp_path / "out.zip"),
                "--data-dir", str(capsule_dir.parent),
                "--period", "not-a-valid-period",
            ],
        )
        assert result.exit_code != 0


# --- review compliance-privacy-20: the bag carries the capsule's evidence ------------


def test_the_bag_carries_every_capsule_file(tmp_path: Path) -> None:
    """Only capsule.yaml, top-level zips and audit-report.json were bagged; the streams,
    inputs/, outputs/ and .seal/ were not, yet manifest-sha256.txt verified clean."""
    import hashlib

    from _seal_capsule import seal_in_place

    from .test_seal_invalid_is_refused import _unsealed_capsule

    # A genuine seal: a capsule whose .seal fails verification is refused, so a stand-in
    # ``{}`` envelope would test the refusal, not the payload. outputs/ is written before
    # sealing: a file the seal does not name is not bagged.
    cap = _unsealed_capsule(tmp_path, "cap-full")
    (cap / "outputs").mkdir()
    (cap / "outputs" / "stdout.txt").write_bytes(b"hello\n")
    (cap / "redaction-proof.json").write_text("{}")  # no proof, no export
    seal_in_place(cap, tmp_path / "seal-work")
    files = {
        path.relative_to(cap).as_posix(): path.read_bytes()
        for path in cap.rglob("*")
        if path.is_file()
    }
    assert {"capsule.yaml", "model-calls.jsonl", "outputs/stdout.txt", ".seal/manifest.dsse"} <= set(
        files
    )
    bag = BagItExporter(capsule_id="cap-full", data_dir=cap).export(output_dir=tmp_path / "bags")
    with zipfile.ZipFile(bag) as zf:
        names = set(zf.namelist())
        manifest = zf.read("cap-full/manifest-sha256.txt").decode()
        for rel, data in files.items():
            assert f"cap-full/data/{rel}" in names, rel
            assert zf.read(f"cap-full/data/{rel}") == data
            assert f"{hashlib.sha256(data).hexdigest()}  data/{rel}\n" in manifest


def test_the_bag_never_contains_itself(tmp_path: Path) -> None:
    cap = tmp_path / "cap-self"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: cap-self\n")
    (cap / "redaction-proof.json").write_text("{}")
    bag = BagItExporter(capsule_id="cap-self", data_dir=cap).export(output_dir=cap)
    with zipfile.ZipFile(bag) as zf:
        assert not [n for n in zf.namelist() if n.endswith("-bag.zip")]


def test_a_naive_created_at_does_not_abort_the_iso_export(tmp_path: Path) -> None:
    """Review compliance-privacy-23: a created_at without an offset raised TypeError
    against the aware audit period, aborting the ISO 42001 export."""
    from datetime import datetime, timezone

    from novafabric.compliance.export.examiner import ISO42001Exporter

    caps = tmp_path / "caps"
    (caps / "run-naive").mkdir(parents=True)
    (caps / "run-naive" / "capsule.yaml").write_text(
        "run_id: run-naive\ncreated_at: '2026-06-01T12:00:00'\n"
    )
    exporter = ISO42001Exporter(
        data_dir=caps,
        period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end=datetime(2026, 12, 31, tzinfo=timezone.utc),
    )
    assert any("run-naive" in str(r) for r in exporter._build_capsule_index())


# --- RFC 8493 layout and the bundled verify.sh ---------------------------------------

#: Names a manifest has to carry exactly: spaces, a percent sign, a line feed.
_AWKWARD = ("outputs/with space.txt", "outputs/50% done", "outputs/two\nlines")


def _bag(tmp_path: Path, extra: tuple[str, ...] = _AWKWARD) -> Path:
    """An extracted bag of a small capsule; the directory holding ``bagit.txt``."""
    cap = tmp_path / "cap-bag"
    for rel in ("inputs/data.csv", *extra):
        (cap / rel).parent.mkdir(parents=True, exist_ok=True)
        (cap / rel).write_text(f"content of {rel!r}\n")
    (cap / "capsule.yaml").write_text("run_id: cap-bag\n")
    (cap / "redaction-proof.json").write_text("{}")
    bag = BagItExporter(capsule_id="cap-bag", data_dir=cap).export(output_dir=tmp_path / "bags")
    with zipfile.ZipFile(bag) as zf:
        zf.extractall(tmp_path / "received")
    return tmp_path / "received" / "cap-bag"


def _verify(bag: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(bag / "verify.sh")], capture_output=True, text=True, timeout=60
    )


def _entries(manifest: Path) -> dict[str, str]:
    """``{filepath: checksum}`` of a manifest, paths as written."""
    lines = manifest.read_text(encoding="utf-8").split("\n")
    return {path: digest for digest, path in (line.split("  ", 1) for line in lines if line)}


def test_manifest_paths_are_relative_to_the_bag_and_encoded(tmp_path: Path) -> None:
    bag = _bag(tmp_path)

    assert set(_entries(bag / "manifest-sha256.txt")) == {
        "data/capsule.yaml",
        "data/redaction-proof.json",
        "data/inputs/data.csv",
        "data/outputs/with space.txt",
        "data/outputs/50%25 done",
        "data/outputs/two%0Alines",
    }


def test_the_tag_manifest_covers_every_other_tag_file(tmp_path: Path) -> None:
    bag = _bag(tmp_path)

    entries = _entries(bag / "tagmanifest-sha256.txt")

    assert set(entries) == {"bagit.txt", "bag-info.txt", "manifest-sha256.txt", "verify.sh"}
    for name, digest in entries.items():
        assert hashlib.sha256((bag / name).read_bytes()).hexdigest() == digest, name


def test_payload_oxum_counts_the_payload(tmp_path: Path) -> None:
    bag = _bag(tmp_path)
    files = [path for path in (bag / "data").rglob("*") if path.is_file()]

    info = (bag / "bag-info.txt").read_text()

    assert f"Payload-Oxum: {sum(f.stat().st_size for f in files)}.{len(files)}\n" in info


def test_a_line_break_in_a_contact_adds_no_bag_info_line(tmp_path: Path) -> None:
    cap = tmp_path / "cap-mail"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: cap-mail\n")
    (cap / "redaction-proof.json").write_text("{}")
    exporter = BagItExporter(capsule_id="cap-mail", data_dir=cap)

    bag = exporter.export(output_dir=tmp_path / "bags", contact_email="a@b.example\nX: y")

    with zipfile.ZipFile(bag) as zf:
        assert "\nX: y" not in zf.read("cap-mail/bag-info.txt").decode()


def test_an_id_that_is_not_one_name_is_refused(tmp_path: Path) -> None:
    cap = tmp_path / "cap-id"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: ../elsewhere\n")
    (cap / "redaction-proof.json").write_text("{}")

    with pytest.raises(ValueError, match="capsule_id"):
        BagItExporter(capsule_id="../elsewhere", data_dir=cap).export(output_dir=tmp_path / "bags")

    assert not (tmp_path / "bags").exists()


def test_a_name_that_is_not_utf8_is_left_out_and_said(tmp_path: Path) -> None:
    cap = tmp_path / "cap-bytes"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: cap-bytes\n")
    (cap / "redaction-proof.json").write_text("{}")
    try:
        (cap / os.fsdecode(b"bad\xff")).write_text("x")
    except (OSError, UnicodeError):
        pytest.skip("this file system takes no such name")

    bag = BagItExporter(capsule_id="cap-bytes", data_dir=cap).export(output_dir=tmp_path / "bags")

    with zipfile.ZipFile(bag) as zf:
        info = zf.read("cap-bytes/bag-info.txt").decode()
        assert not [name for name in zf.namelist() if "bad" in name]
    assert "Payload-Omitted: bad\\udcff (name is not UTF-8)" in info


def test_verify_sh_accepts_the_bag_it_came_with(tmp_path: Path) -> None:
    result = _verify(_bag(tmp_path))

    assert result.returncode == 0, result.stderr
    assert "no signature is checked" in result.stdout


def _empty_manifest(bag: Path) -> None:
    (bag / "manifest-sha256.txt").write_text("")


def _no_manifest(bag: Path) -> None:
    (bag / "manifest-sha256.txt").unlink()


def _no_tag_manifest(bag: Path) -> None:
    (bag / "tagmanifest-sha256.txt").unlink()


def _changed_file(bag: Path) -> None:
    (bag / "data" / "outputs" / "with space.txt").write_text("changed\n")


def _missing_file(bag: Path) -> None:
    (bag / "data" / "outputs" / "with space.txt").unlink()


def _unlisted_file(bag: Path) -> None:
    (bag / "data" / "outputs" / "added later.txt").write_text("x")


def _unlisted_hidden_file(bag: Path) -> None:
    (bag / "data" / ".added").write_text("x")


def _linked_file(bag: Path) -> None:
    target = bag / "data" / "inputs" / "data.csv"
    copy = bag.parent / "copy.csv"
    copy.write_bytes(target.read_bytes())
    target.unlink()
    target.symlink_to(copy)


def _rewritten_manifest(bag: Path) -> None:
    changed = bag / "data" / "inputs" / "data.csv"
    before = hashlib.sha256(changed.read_bytes()).hexdigest()
    changed.write_text("changed\n")
    manifest = bag / "manifest-sha256.txt"
    after = hashlib.sha256(changed.read_bytes()).hexdigest()
    manifest.write_text(manifest.read_text().replace(before, after))


@pytest.mark.parametrize(
    "tamper",
    [
        _empty_manifest,
        _no_manifest,
        _no_tag_manifest,
        _changed_file,
        _missing_file,
        _unlisted_file,
        _unlisted_hidden_file,
        _linked_file,
        _rewritten_manifest,
    ],
)
def test_verify_sh_fails_on_a_bag_that_does_not_match(
    tmp_path: Path, tamper: Callable[[Path], None]
) -> None:
    bag = _bag(tmp_path)
    tamper(bag)

    result = _verify(bag)

    assert result.returncode != 0, result.stdout
    assert "FAIL:" in result.stderr
