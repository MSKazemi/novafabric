"""Slice A4 — `nova energy` CLI surface (ADR-0093)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capsule.ulid_util import new_ulid
from novafabric.cli.energy import app
from novafabric.energy._attribution import load_receipts
from novafabric.runners._slurm_energy import capture_slurm_energy

runner = CliRunner()


def _capsule(tmp: Path) -> Path:
    (tmp / "capsule.yaml").write_text(f"run_id: {new_ulid()}\n")
    (tmp / "model-calls.jsonl").write_text(
        json.dumps({"model_call_id": new_ulid(), "model": "gpt-4"}) + "\n"
    )
    return tmp


def test_probe_runs_and_reports(tmp_path):
    result = runner.invoke(app, ["probe", "--rapl-base", str(tmp_path / "none")])
    assert result.exit_code == 0
    assert "counter" in result.output.lower()


def test_attest_writes_receipts(tmp_path):
    capsule = _capsule(tmp_path)
    result = runner.invoke(
        app, ["attest", str(capsule), "--rapl-base", str(tmp_path / "none")]
    )
    assert result.exit_code == 0
    receipts = capsule / "energy-receipts.jsonl"
    assert receipts.exists()
    assert len([ln for ln in receipts.read_text().splitlines() if ln.strip()]) == 1


@pytest.mark.parametrize(
    "sample",
    [
        '{"ts": 1, "domains_uj": {"intel-rapl:0": "abc"}}',
        '{"ts": 1, "domains_uj": {"intel-rapl:0": null}}',
        '{"ts": 1, "domains_uj": {"intel-rapl:0": Infinity}}',
        '{"ts": 1, "domains_uj": {"intel-rapl:0": 5}, "max_range_uj": {"intel-rapl:0": [1]}}',
    ],
)
def test_attest_names_a_sample_that_is_not_a_number(tmp_path, sample):
    capsule = _capsule(tmp_path)
    (capsule / "energy-samples.jsonl").write_text(sample + "\n")

    result = runner.invoke(
        app, ["attest", str(capsule), "--rapl-base", str(tmp_path / "none")]
    )

    assert result.exit_code == 2
    assert isinstance(result.exception, SystemExit)
    assert "energy-samples.jsonl" in result.output
    assert not (capsule / "energy-receipts.jsonl").exists()


def test_verify_passes_on_honest_receipts(tmp_path):
    capsule = _capsule(tmp_path)
    runner.invoke(app, ["attest", str(capsule), "--rapl-base", str(tmp_path / "none")])
    result = runner.invoke(app, ["verify", str(capsule)])
    assert result.exit_code == 0


def test_verify_fails_on_forged_measured_receipt(tmp_path):
    capsule = _capsule(tmp_path)
    forged = {
        "schema_version": "0.1.0",
        "receipt_id": new_ulid(),
        "action_ref": {"kind": "model_call", "id": new_ulid()},
        "run_id": new_ulid(),
        "capsule_id": "capsule:x",
        "measured_joules": 999.0,
        "measurement_source": "nvml",
        "measurement_scope": "per_process",
        "confidence": "measured",
        "attribution_method": "direct_counter",
        "carbon_g_co2e": None,
        "grid_intensity_g_per_kwh": None,
        "carbon_accounting_mode": "unknown",
        "hardware": {"node_id": "n1", "counters_available": []},
        "payload_hash": "sha256:" + "0" * 64,
        "generated_at": "2026-06-19T00:00:00+00:00",
    }
    (capsule / "energy-receipts.jsonl").write_text(json.dumps(forged) + "\n")
    result = runner.invoke(app, ["verify", str(capsule)])
    assert result.exit_code != 0


def test_verify_out_of_enum_source_is_integrity_failure_not_crash(tmp_path):
    """A receipt with an unknown measurement_source must exit 3, not traceback."""
    capsule = _capsule(tmp_path)
    forged = {
        "schema_version": "0.1.0",
        "receipt_id": new_ulid(),
        "action_ref": {"kind": "model_call", "id": new_ulid()},
        "run_id": new_ulid(),
        "capsule_id": "capsule:x",
        "measured_joules": 1.0,
        "measurement_source": "rapl",  # not a valid enum member
        "measurement_scope": "per_process",
        "confidence": "measured",
        "attribution_method": "direct_counter",
        "carbon_g_co2e": None,
        "grid_intensity_g_per_kwh": None,
        "carbon_accounting_mode": "unknown",
        "hardware": {"node_id": "n1", "counters_available": []},
        "payload_hash": "sha256:" + "0" * 64,
        "generated_at": "2026-06-19T00:00:00+00:00",
    }
    (capsule / "energy-receipts.jsonl").write_text(json.dumps(forged) + "\n")
    result = runner.invoke(app, ["verify", str(capsule)])
    assert result.exit_code == 3
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "does not conform" in result.output


def test_verify_ok_when_no_receipts(tmp_path):
    capsule = _capsule(tmp_path)
    result = runner.invoke(app, ["verify", str(capsule)])
    assert result.exit_code == 0
    assert "no energy-receipts" in result.output.lower()


def test_report_json_format(tmp_path):
    capsule = _capsule(tmp_path)
    runner.invoke(app, ["attest", str(capsule), "--rapl-base", str(tmp_path / "none")])
    result = runner.invoke(app, ["report", str(capsule), "--format", "json"])
    assert result.exit_code == 0
    assert json.loads(result.output)[0]["confidence"] == "unknown"


def test_report_lists_receipts(tmp_path):
    capsule = _capsule(tmp_path)
    runner.invoke(app, ["attest", str(capsule), "--rapl-base", str(tmp_path / "none")])
    result = runner.invoke(app, ["report", str(capsule)])
    assert result.exit_code == 0
    assert "unavailable" in result.output.lower()


def test_attest_keeps_the_slurm_job_receipt(tmp_path):
    capsule = _capsule(tmp_path)
    measured = capture_slurm_energy(
        capsule_dir=capsule,
        job_id="4242",
        sacct_output="ConsumedEnergyRaw|Elapsed|NNodes\n48000|00:00:30|1\n",
        run_id="r",
        node_id="n1",
    )
    assert measured is not None

    for _ in range(2):  # a second run must not duplicate or drop it
        result = runner.invoke(
            app, ["attest", str(capsule), "--rapl-base", str(tmp_path / "none")]
        )
        assert result.exit_code == 0

    receipts = load_receipts(capsule)
    assert sorted(r.action_ref.kind.value for r in receipts) == ["job_step", "model_call"]
    kept = next(r for r in receipts if r.action_ref.kind.value == "job_step")
    assert kept.to_record() == measured.to_record()


@pytest.mark.parametrize("command", ["verify", "report"])
@pytest.mark.parametrize("bad", [b"not json\n", b'{"receipt_id": "cut', b"[1]\n", b"\xff\n"])
def test_an_unreadable_line_is_never_skipped(tmp_path, command, bad):
    capsule = _capsule(tmp_path)
    runner.invoke(app, ["attest", str(capsule), "--rapl-base", str(tmp_path / "none")])
    receipts = capsule / "energy-receipts.jsonl"
    receipts.write_bytes(receipts.read_bytes() + bad)  # after one honest receipt

    result = runner.invoke(app, [command, str(capsule)])

    assert result.exit_code == 3
    assert isinstance(result.exception, SystemExit)
    assert "OK:" not in result.output


def test_verify_ignores_blank_lines(tmp_path):
    capsule = _capsule(tmp_path)
    runner.invoke(app, ["attest", str(capsule), "--rapl-base", str(tmp_path / "none")])
    receipts = capsule / "energy-receipts.jsonl"
    receipts.write_text("\n" + receipts.read_text() + "\n\n")

    result = runner.invoke(app, ["verify", str(capsule)])

    assert result.exit_code == 0
    assert "OK: 1 receipt(s)" in result.output


@pytest.mark.parametrize("command", ["verify", "report"])
def test_a_missing_capsule_directory_is_not_a_pass(tmp_path, command):
    result = runner.invoke(app, [command, str(tmp_path / "no-such-capsule")])

    assert result.exit_code == 2
    assert isinstance(result.exception, SystemExit)


@pytest.mark.parametrize("content", [b"not json\n", b'{"action_ref": 1}\n', b"\xff\n"])
def test_attest_leaves_an_unreadable_receipts_file_unchanged(tmp_path, content):
    capsule = _capsule(tmp_path)
    receipts = capsule / "energy-receipts.jsonl"
    receipts.write_bytes(content)

    result = runner.invoke(
        app, ["attest", str(capsule), "--rapl-base", str(tmp_path / "none")]
    )

    assert result.exit_code == 2
    assert isinstance(result.exception, SystemExit)
    assert receipts.read_bytes() == content
