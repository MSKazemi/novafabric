"""ADR-0132 D3/D4 — the ``nova cost usage-breakdown`` CLI."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _write(tmp_path: Path, name: str, doc) -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(doc))
    return p


def test_reads_bare_usage_totals(tmp_path):
    doc = {"input_tokens": 60, "output_tokens": 40, "reasoning_tokens": 10}
    result = runner.invoke(
        app, ["cost", "usage-breakdown", str(_write(tmp_path, "u.json", doc)), "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["counted_tokens"] == 110
    assert payload["has_reasoning_tokens"] is True


def test_reads_from_manifest_usage_totals_key(tmp_path):
    manifest = {"schema_version": "1", "usage_totals": {"input_tokens": 100, "cached_tokens": 25}}
    result = runner.invoke(
        app, ["cost", "usage-breakdown", str(_write(tmp_path, "manifest.json", manifest)), "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["cached_read_ratio"] == 0.25


def test_render_exit_zero(tmp_path):
    doc = {"input_tokens": 50, "audio_input_tokens": 50}
    result = runner.invoke(app, ["cost", "usage-breakdown", str(_write(tmp_path, "u.json", doc))])
    assert result.exit_code == 0, result.output
    assert "composition" in result.output.lower()


@pytest.mark.parametrize("target", ["", "capsule.yaml"])
def test_reads_a_capsule_as_capture_writes_it(tmp_path, target):
    """Capture puts usage_totals in capsule.yaml; there is no manifest.json."""
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(
        "run_id: r-1\nusage_totals:\n  input_tokens: 100\n  cached_tokens: 25\n"
    )
    result = runner.invoke(app, ["cost", "usage-breakdown", str(capsule / target), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["cached_read_ratio"] == 0.25


def test_capsule_yaml_without_usage_totals_is_unknown(tmp_path):
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r-1\ninput_tokens: 5\n")
    result = runner.invoke(app, ["cost", "usage-breakdown", str(capsule), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["counted_tokens"] is None


def test_directory_without_a_manifest_exits_two(tmp_path):
    result = runner.invoke(app, ["cost", "usage-breakdown", str(tmp_path)])
    assert result.exit_code == 2


def test_undecodable_document_exits_two(tmp_path):
    document = tmp_path / "usage.json"
    document.write_bytes(b"\xff\xfe\x00")
    result = runner.invoke(app, ["cost", "usage-breakdown", str(document)])
    assert result.exit_code == 2
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_missing_file_exits_two(tmp_path):
    result = runner.invoke(app, ["cost", "usage-breakdown", str(tmp_path / "nope.json")])
    assert result.exit_code == 2


def test_non_object_usage_totals_exits_two(tmp_path):
    doc = {"usage_totals": "nope"}
    result = runner.invoke(
        app, ["cost", "usage-breakdown", str(_write(tmp_path, "bad.json", doc))]
    )
    assert result.exit_code == 2


def test_manifest_without_usage_totals_is_unknown(tmp_path):
    doc = _write(tmp_path, "manifest.json", {"schema_version": "1", "run_id": "r-1"})
    as_json = runner.invoke(app, ["cost", "usage-breakdown", str(doc), "--json"])
    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.output)["counted_tokens"] is None
    text = runner.invoke(app, ["cost", "usage-breakdown", str(doc)])
    assert text.exit_code == 0, text.output
    assert "unknown" in text.output
    assert "0 summed" not in text.output


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root ignores permissions"
)
@pytest.mark.parametrize("target", ["u.json", "capsule", "capsule/capsule.yaml"])
def test_a_path_that_cannot_be_searched_is_one_error_line(tmp_path, target):
    """Before Python 3.14 ``Path.exists`` raises here; the root group answers for it."""
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        result = runner.invoke(app, ["cost", "usage-breakdown", str(locked / target)])
    finally:
        locked.chmod(0o700)
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
