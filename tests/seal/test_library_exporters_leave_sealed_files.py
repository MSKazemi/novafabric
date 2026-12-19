"""A library exporter never writes over a file a capsule's seal covers.

The command line refuses these paths before a command runs; a caller of the
Python API gets the same refusal from the exporter itself.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()

#: ``module:function`` and the parameter that names the file it writes.
EXPORTERS: dict[str, str] = {
    "compliance.export.examiner:PCCPExporter.export": "output_path",
    "compliance.export.examiner:ISO42001Exporter.export": "output_path",
    "compliance.export.gdpr_ropa:GDPRRoPAExporter.export_json": "output_path",
    "compliance.export.hipaa_safe_harbor:HIPAASafeHarborExporter.export_json": "output_path",
    "compliance.export.nist_rmf:NISTAIRMFReporter.export_json": "output_path",
    "compliance.export.ro_crate:_write_crate": "output_path",
    "diff._report:DiffReport.write": "output_path",
    "eval.hf_receipt:write_eval_results": "path",
    "eval.inspect_eval_log:export_eval_archive": "output",
    "eval.regression_bridge:_write_dataset": "path",
    "export_blob.airgap:build_bundle": "out_path",
    "interop.grc_export:write_grc_export": "path",
    "interop.mlflow_link:write_receipt": "path",
    "lineage._ol_transport:emit_file": "path",
    "session.bundle:export_session_bundle": "output_path",
    "trend.html:write_trend_html": "output",
    "viewer.html:_write_page": "out_path",
    "support_bundle:build_support_bundle": "output_path",
    "evidence.bundle:reseal_bundle_members": "bundle_path",
}


def _function(name: str) -> Any:
    module, _, qualname = name.partition(":")
    found: Any = importlib.import_module(f"novafabric.{module}")
    for part in qualname.split("."):
        found = getattr(found, part)
    return found


def _call(name: str, param: str, path: Path) -> None:
    """Call the exporter with *path*; the check comes before any other argument is used."""
    function = _function(name)
    arguments = {
        key: MagicMock() if key == "self" else None
        for key, value in inspect.signature(function).parameters.items()
        if value.default is value.empty
    }
    function(**{**arguments, param: path})


def _capture(tmp_path: Path) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    return orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir


def _state(capsule: Path) -> dict[str, bytes]:
    return {
        p.relative_to(capsule).as_posix(): p.read_bytes()
        for p in sorted(capsule.rglob("*"))
        if p.is_file()
    }


def _verify(capsule: Path) -> int:
    return runner.invoke(app, ["verify", str(capsule)]).exit_code


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("name", sorted(EXPORTERS))
def test_an_exporter_does_not_write_over_a_covered_file(name: str, tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _state(capsule)

    with pytest.raises(SealedCapsuleError, match="Nothing was written"):
        _call(name, EXPORTERS[name], capsule / "capsule.yaml")

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_the_bundle_builder_does_not_write_over_a_covered_file(tmp_path: Path) -> None:
    from novafabric.evidence.bundle import EvidenceBundleBuilder

    capsule = _capture(tmp_path)
    before = _state(capsule)
    builder = SimpleNamespace(_output_path=capsule / "capsule.yaml")

    with pytest.raises(SealedCapsuleError):
        EvidenceBundleBuilder.build(builder)  # type: ignore[arg-type]

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_link_to_a_covered_file_is_not_written_through(tmp_path: Path) -> None:
    from novafabric.lineage._ol_transport import emit_file

    capsule = _capture(tmp_path)
    before = _state(capsule)
    link = tmp_path / "events.jsonl"
    link.symlink_to(capsule / "capsule.yaml")

    with pytest.raises(SealedCapsuleError):
        emit_file([{"a": 1}], link)

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_new_file_in_a_sealed_capsule_is_written_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.lineage._ol_transport import emit_file

    capsule = _capture(tmp_path)

    with caplog.at_level(logging.WARNING):
        emit_file([{"a": 1}], capsule / "events.jsonl")

    assert (capsule / "events.jsonl").is_file() and _verify(capsule) == 0
    assert caplog.text.count("the seal does not cover it") == 1


@pytest.mark.usefixtures("sealing")
def test_a_command_warns_once_about_an_output_in_a_sealed_capsule(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    capsule = _capture(tmp_path)

    with caplog.at_level(logging.WARNING):
        result = runner.invoke(
            app,
            ["export", str(capsule), "--html", "--output", str(capsule / "page.html")],
        )

    assert result.exit_code == 0, result.output
    assert result.stderr.count("the seal does not cover") == 1, result.stderr
    assert "the seal does not cover it" not in caplog.text


def test_an_unsealed_capsule_is_written_without_a_word(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.lineage._ol_transport import emit_file

    capsule = _capture(tmp_path)

    with caplog.at_level(logging.WARNING):
        emit_file([{"a": 1}], capsule / "events.jsonl")

    assert "seal" not in caplog.text
