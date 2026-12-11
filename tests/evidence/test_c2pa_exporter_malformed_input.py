"""``nova export-c2pa`` on capsule files it cannot use: a named error, never a traceback.

Before the fix a malformed ``capsule.yaml`` raised ``yaml.YAMLError`` (not the
documented ``ValueError``, so the CLI handler missed it), an unquoted YAML
timestamp made ``json.dumps`` raise ``TypeError``, a ``command`` mapping raised
``KeyError``, and a ``model-calls.jsonl`` line that was a JSON array raised
``AttributeError``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.c2pa_exporter import C2PAManifestExporter, export_c2pa

runner = CliRunner()


def _run_assertion(doc: dict) -> dict:
    entry = doc["manifests"][doc["active_manifest"]]
    return next(a for a in entry["assertions"] if a["label"] == "novafabric.run")["data"]


def _capsule(tmp_path: Path, manifest_text: str, calls: str | None = None) -> Path:
    d = tmp_path / "cap"
    d.mkdir()
    (d / "capsule.yaml").write_text(manifest_text)
    if calls is not None:
        (d / "model-calls.jsonl").write_text(calls)
    return d


def test_invalid_yaml_raises_the_documented_value_error(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "run_id: [unclosed\n")
    with pytest.raises(ValueError, match="not valid YAML"):
        C2PAManifestExporter().build_manifest(cap)


def test_invalid_yaml_exits_1_without_a_traceback(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "run_id: [unclosed\n")
    result = runner.invoke(app, ["export-c2pa", str(cap)])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "not valid YAML" in " ".join(result.output.split())  # rich may wrap
    assert not (cap / "c2pa-manifest.json").exists()


def test_unquoted_timestamp_is_written_as_iso_text(tmp_path: Path) -> None:
    cap = _capsule(
        tmp_path,
        "run_id: r1\ncreated_at: 2024-01-01T00:00:00Z\nnovafabric_version: 0.110\n",
    )
    out = export_c2pa(cap, tmp_path / "out.json")
    data = _run_assertion(json.loads(out.read_text()))
    assert data["created_at"].startswith("2024-01-01T00:00:00")
    assert data["novafabric_version"] == 0.11


def test_unquoted_date_is_written_as_iso_text(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "run_id: r1\ncreated_at: 2024-01-01\n")
    data = _run_assertion(C2PAManifestExporter().build_manifest(cap))
    assert data["created_at"] == "2024-01-01"
    json.dumps(data)  # serialisable


@pytest.mark.parametrize(
    ("command", "expected_title"),
    [
        (["python", "agent.py"], "python"),
        ([], "r1"),
        ("python agent.py", "r1"),
        ({"argv": ["python"]}, "r1"),
    ],
)
def test_title_reads_only_an_argv_list(
    tmp_path: Path, command: object, expected_title: str
) -> None:
    cap = _capsule(tmp_path, yaml.safe_dump({"run_id": "r1", "command": command}))
    doc = C2PAManifestExporter().build_manifest(cap)
    assert doc["manifests"][doc["active_manifest"]]["title"] == expected_title


def test_non_object_model_call_lines_are_skipped(tmp_path: Path) -> None:
    calls = "[1, 2]\n\"text\"\n5\n" + json.dumps({"model": "gpt-4o", "provider": "openai"}) + "\n"
    cap = _capsule(tmp_path, "run_id: r1\n", calls)
    data = _run_assertion(C2PAManifestExporter().build_manifest(cap))
    assert data["model"] == "gpt-4o"
    assert data["provider"] == "openai"


def test_only_object_lines_means_unknown_model(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "run_id: r1\n", "[1]\nnull\n")
    data = _run_assertion(C2PAManifestExporter().build_manifest(cap))
    assert data["model"] == "unknown"
    assert data["provider"] == "unknown"


def test_non_string_model_fields_fall_through(tmp_path: Path) -> None:
    calls = json.dumps({"gen_ai.request.model": 5, "model": "gpt-4o", "gen_ai.system": []}) + "\n"
    cap = _capsule(tmp_path, "run_id: r1\n", calls)
    data = _run_assertion(C2PAManifestExporter().build_manifest(cap))
    assert data["model"] == "gpt-4o"
    assert data["provider"] == "unknown"
