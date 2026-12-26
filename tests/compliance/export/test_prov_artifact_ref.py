"""A lineage ``artifact_ref`` that is not an object is refused by the PROV exports.

The lineage-edge schema types it as an object. It used to end both formats in an
``AttributeError``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric.cli.main import app
from novafabric.compliance.export.prov_json import export_prov_json
from novafabric.compliance.export.prov_n import export_prov_n


def _capsule(capsule: Path, end: str, ref: Any) -> Path:
    good = {"edge_type": "consumed", "source": {"kind": "run", "run_id": "r"}, "target": "d"}
    bad = {"edge_type": "produced_by", end: {"kind": "artifact", "artifact_ref": ref}}
    (capsule / "lineage.jsonl").write_text(
        json.dumps(good) + "\n" + json.dumps(bad) + "\n", encoding="utf-8"
    )
    return capsule


@pytest.mark.parametrize("export", [export_prov_json, export_prov_n])
@pytest.mark.parametrize("end", ["source", "target"])
@pytest.mark.parametrize("ref", ["out.bin", ["out.bin"], ""])
def test_the_export_names_the_line_it_refuses(
    minimal_capsule_dir: Path, export: Any, end: str, ref: Any
) -> None:
    capsule = _capsule(minimal_capsule_dir, end, ref)

    with pytest.raises(CapsuleRequiredFileError) as refused:
        export(capsule)

    assert f"lineage.jsonl line 2: '{end}' artifact_ref is not an object" in str(refused.value)


@pytest.mark.parametrize("fmt", ["prov-json", "prov-n"])
def test_the_command_refuses_without_a_traceback_or_a_file(
    minimal_capsule_dir: Path, tmp_path: Path, fmt: str
) -> None:
    capsule = _capsule(minimal_capsule_dir, "source", "out.bin")
    out = tmp_path / "prov.out"

    result = CliRunner().invoke(
        app, ["lineage", "export-prov", str(capsule), "--format", fmt, "-o", str(out)]
    )

    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit)
    assert "artifact_ref is not an object" in result.output
    assert not out.exists()
