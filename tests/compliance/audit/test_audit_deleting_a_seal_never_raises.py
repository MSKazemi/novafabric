"""What ``nova audit`` counts when a capsule carries no seal, or a broken one.

Where seals are required (sealing configured on the host, or ``--require-seal``) a capsule
without a seal cannot be told from one whose seal was removed, so only files that a
verifying seal covers are scored: deleting a ``.seal`` never raises a score. Elsewhere the
files of an unsealed capsule are scored as before and reported as "integrity not
established". A file under a broken seal is never scored.
"""

from __future__ import annotations

import json
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from compliance.export.test_seal_invalid_is_refused import (
    _sealed_capsule,
    _unsealed_capsule,
)
from novafabric.cli.audit import app as audit_app
from novafabric.compliance.audit.engine import INTEGRITY_NOTE, AuditEngine
from novafabric.compliance.audit.loader import load_profile
from novafabric.compliance.audit.models import AuditReport

runner = CliRunner()

PROFILES = [
    "eu-ai-act-high-risk",
    "gdpr",
    "iso42001",
    "nist-ai-rmf",
    "scientific-reproducibility",
    "soc2-type2",
]
STREAMS = {
    "model-calls.jsonl": '{"model": "m"}\n',
    "tool-calls.jsonl": '{"tool": "t"}\n',
    "lineage.jsonl": '{"edge": "e"}\n',
    "tool-permission-events.jsonl": '{"decision": "deny"}\n',
}
_ONE_CONTROL = """\
id: one
name: One control
framework: In-house
version: "1"
controls:
  - id: C-LOG
    title: Calls are recorded
    description: Model calls are recorded.
    evidence_requirements:
      - evidence_type: model_calls
        description: model calls
"""


@pytest.fixture(autouse=True)
def no_sealing_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A default install: no ``novaseal.yaml``. Returns its ``NOVAFABRIC_HOME``."""
    home = tmp_path / "nova-home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    return home


def _add_streams(capsule: Path) -> None:
    for name, line in STREAMS.items():
        (capsule / name).write_text(line)


def _intact(root: Path) -> Path:
    return _sealed_capsule(root)


def _files_added_after_sealing(root: Path) -> Path:
    capsule = _sealed_capsule(root)
    _add_streams(capsule)
    return capsule


def _seal_without_file_digests(root: Path) -> Path:
    capsule = _sealed_capsule(root, bind_evidence=False)
    _add_streams(capsule)
    return capsule


def _edited_stream(root: Path) -> Path:
    capsule = _sealed_capsule(root)
    _add_streams(capsule)
    (capsule / "model-calls.jsonl").write_text('{"model": "edited"}\n')
    return capsule


def _damaged_envelope(root: Path) -> Path:
    capsule = _sealed_capsule(root)
    _add_streams(capsule)
    (capsule / ".seal" / "manifest.dsse").write_bytes(b"{}")
    return capsule


SHAPES: list[Callable[[Path], Path]] = [
    _intact,
    _files_added_after_sealing,
    _seal_without_file_digests,
    _edited_stream,
    _damaged_envelope,
]


def _scan(capsule: Path, profile: str, *, require_seal: bool = False) -> AuditReport:
    return AuditEngine(
        capsule.parent, load_profile(profile), capsule_paths=[capsule], require_seal=require_seal
    ).scan()


def _control(report: AuditReport, control_id: str = "AIA-ART13-TRANSPARENCY"):  # type: ignore[no-untyped-def]
    return next(c for c in report.coverages if c.control_id == control_id)


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("shape", SHAPES, ids=lambda shape: shape.__name__.strip("_"))
def test_where_seals_are_required_deleting_one_never_raises_a_score(
    shape: Callable[[Path], Path], profile: str, tmp_path: Path
) -> None:
    capsule = shape(tmp_path)
    before = _scan(capsule, profile, require_seal=True)

    shutil.rmtree(capsule / ".seal")
    after = _scan(capsule, profile, require_seal=True)

    assert after.overall_score <= before.overall_score
    for was, now in zip(before.coverages, after.coverages, strict=True):
        if now.status != "not_applicable" and was.status != "not_applicable":
            assert now.coverage_score <= was.coverage_score, now.control_id


@pytest.mark.parametrize("require_seal", [False, True])
@pytest.mark.parametrize("shape", [_edited_stream, _damaged_envelope])
def test_a_broken_seal_is_never_counted(
    shape: Callable[[Path], Path], require_seal: bool, tmp_path: Path
) -> None:
    report = _scan(shape(tmp_path), "eu-ai-act-high-risk", require_seal=require_seal)

    assert report.overall_score == 0.0
    assert [f.code for f in report.findings] == ["seal_invalid"]


def test_a_default_install_still_counts_unsealed_files_and_labels_them(tmp_path: Path) -> None:
    report = _scan(_unsealed_capsule(tmp_path), "eu-ai-act-high-risk")

    record = _control(report)
    assert record.status == "covered" and record.capsule_ids == ["unsealed"]
    assert record.evidence_found == ["Model call records"]
    assert record.evidence_integrity_not_established == ["Model call records"]
    assert record.integrity_not_established_capsule_ids == ["unsealed"]
    assert report.seal_required is False
    assert [(f.code, f.capsule_id, f.blocking) for f in report.findings] == [
        ("integrity_not_established", "unsealed", False)
    ]


def test_require_seal_leaves_unsealed_files_out(tmp_path: Path) -> None:
    report = _scan(_unsealed_capsule(tmp_path), "eu-ai-act-high-risk", require_seal=True)

    record = _control(report)
    assert record.status == "missing" and record.capsule_ids == []
    assert record.evidence_missing == [f"Model call records — {INTEGRITY_NOTE}"]
    assert record.evidence_integrity_not_established == ["Model call records"]
    assert report.seal_required is True and report.overall_score == 0.0
    assert [f.code for f in report.findings] == ["integrity_not_established"]


@pytest.mark.parametrize("setup", ["configured", "broken"])
def test_configured_sealing_requires_seals(
    setup: str, no_sealing_configured: Path, tmp_path: Path
) -> None:
    if setup == "configured":
        _sealed_capsule(tmp_path / "other")  # leaves a key and certificate behind
        work = tmp_path / "other" / "_seal-sealed"
        (no_sealing_configured / "novaseal.yaml").write_text(
            f"profile: local\nkey_path: {work / 'seal.key'}\ncert_path: {work / 'seal.crt'}\n"
        )
    else:
        (no_sealing_configured / "novaseal.yaml").write_text("profile: local\n")

    report = _scan(_unsealed_capsule(tmp_path), "eu-ai-act-high-risk")

    assert report.seal_required is True
    assert _control(report).status == "missing"


def test_a_sealed_file_meeting_a_requirement_needs_no_label(tmp_path: Path) -> None:
    sealed = _sealed_capsule(tmp_path)
    unsealed = _unsealed_capsule(tmp_path)

    report = AuditEngine(
        tmp_path, load_profile("eu-ai-act-high-risk"), capsule_paths=[sealed, unsealed]
    ).scan()

    record = _control(report)
    assert record.status == "covered"
    assert record.evidence_integrity_not_established == []
    assert record.integrity_not_established_capsule_ids == ["unsealed"]


@pytest.mark.parametrize(
    ("flags", "exit_code"), [([], 0), (["--require-seal"], 1)], ids=["default", "require-seal"]
)
@pytest.mark.parametrize("command", ["map", "coverage"])
def test_the_gates_of_a_default_install_do_not_change(
    command: str, flags: list[str], exit_code: int, tmp_path: Path
) -> None:
    (tmp_path / "capsules").mkdir()
    _unsealed_capsule(tmp_path / "capsules")
    profile = tmp_path / "one.yaml"
    profile.write_text(_ONE_CONTROL)

    result = runner.invoke(
        audit_app, [command, "--data-dir", str(tmp_path), "--profile", str(profile), *flags]
    )

    flat = " ".join(result.output.split())
    assert result.exit_code == exit_code, result.output
    assert "integrity_not_established — 1 capsule(s) without a seal" in flat


@pytest.mark.parametrize("command", ["report", "bundle"])
def test_report_and_bundle_honour_require_seal(command: str, tmp_path: Path) -> None:
    (tmp_path / "capsules").mkdir()
    capsule = _unsealed_capsule(tmp_path / "capsules")
    (capsule / "redaction-proof.json").write_text("{}")  # the bundle copies redacted files only
    out = tmp_path / "out"

    result = runner.invoke(
        audit_app,
        [command, "--data-dir", str(tmp_path), "--profile", "eu-ai-act-high-risk",
         "--require-seal", "--output", str(out)],
    )

    assert result.exit_code == 0, result.output
    if command == "report":
        report = json.loads(out.read_text())
    else:
        with zipfile.ZipFile(out) as zf:
            report = json.loads(zf.read("audit-report.json"))
            # not scored, but the auditor still gets the files
            assert f"capsules/{capsule.name}/model-calls.jsonl" in zf.namelist()
    assert report["seal_required"] is True and report["overall_score"] == 0.0
