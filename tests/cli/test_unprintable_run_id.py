"""A capsule whose ``run_id`` cannot be written as text goes by its folder name.

``str()`` of a YAML integer of thousands of digits raises ``ValueError``, and ``str()`` of a
``!!binary`` value is ``b'...'``, which names nothing. Every command about one capsule took
``str(run_id)`` of the manifest as it came.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export.annex_iv import AnnexIVExporter
from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter
from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter
from novafabric.compliance.system_card import SystemCardGenerator
from novafabric.diagnose.attribution import attribute_failure
from novafabric.diagnose.causal_graph import causal_root_candidates
from novafabric.diagnose.claim_audit import audit_claims
from novafabric.envelopes.intoto import _read_run_id as intoto_run_id
from novafabric.eval.annotation_store import _capsule_facts
from novafabric.otel.genai_emitter import emit_spans
from novafabric.viewer.view import build_capsule_view

FOLDER = "01AAAAAAAAAAAAAAAAAAAAAAAA"
VALUES = {"huge-int": "0x" + "f" * 5000, "binary": "!!binary aGk="}


def _capsule(root: Path, run_id: str) -> Path:
    cdir = root / FOLDER
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(
        f"run_id: {run_id}\n"
        "status: failed\n"
        'created_at: "2026-01-01T00:00:00Z"\n'
        "command: [agent]\n",
        encoding="utf-8",
    )
    for name in ("trace.jsonl", "tool-calls.jsonl", "model-calls.jsonl"):
        (cdir / name).write_text("", encoding="utf-8")
    return cdir


@pytest.fixture(params=sorted(VALUES))
def capsule(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    return _capsule(tmp_path / "capsules", VALUES[request.param])


FUNCTIONS: dict[str, Callable[[Path], Any]] = {
    "annotations": _capsule_facts,
    "view": build_capsule_view,
    "causal-roots": causal_root_candidates,
    "attribution": attribute_failure,
    "claim-audit": audit_claims,
    "genai-spans": emit_spans,
    "intoto": intoto_run_id,
    "annex-iv": lambda cdir: AnnexIVExporter().build_annex_iv_document("deployment-1", cdir),
    "gdpr-ropa": lambda cdir: GDPRRoPAExporter().build_ropa_entry(cdir),
    "nist-rmf": lambda cdir: NISTAIRMFReporter().build_report(cdir),
    "system-card": lambda cdir: SystemCardGenerator().build_card(cdir),
}


@pytest.mark.parametrize("name", sorted(FUNCTIONS))
def test_a_function_about_one_capsule_reads_it(capsule: Path, name: str) -> None:
    result = repr(FUNCTIONS[name](capsule))

    assert "b'hi'" not in result
    assert "ffffffff" not in result


#: The arguments before and after the capsule's path.
COMMANDS: dict[str, tuple[list[str], list[str]]] = {
    "classify": (["classify", "from-capsule"], []),
    "aibom": (["export-aibom"], []),
    "c2pa": (["export-c2pa"], []),
    "adverse-action": (["export-adverse-action"], []),
    "cat": (["export-cat"], []),
    "genai-profile": (["export-compliance", "genai-profile"], []),
    "hipaa": (["export-hipaa-proof"], []),
    "prov": (["lineage", "export-prov"], []),
    "openlineage": (["lineage", "emit-openlineage"], []),
    "kg": (["kg", "build-provenance"], []),
    "completeness": (["evidence", "completeness"], []),
}


@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_a_command_about_one_capsule_runs_as_with_any_run_id(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    before, after = COMMANDS[name]
    results = []
    for cdir in (_capsule(tmp_path / "plain", FOLDER), capsule):
        work = cdir.parent / "work"
        work.mkdir()
        monkeypatch.chdir(work)
        results.append(CliRunner().invoke(app, [*before, str(cdir), *after]))
    plain, odd = results

    assert odd.exception is None or isinstance(odd.exception, SystemExit), repr(odd.exception)
    assert odd.exit_code == plain.exit_code, odd.output
    written = "".join(
        f.read_text(encoding="utf-8", errors="replace")
        for f in (capsule.parent / "work").rglob("*")
        if f.is_file()
    )
    assert "b'hi'" not in odd.output + written
    assert "4300" not in odd.output
