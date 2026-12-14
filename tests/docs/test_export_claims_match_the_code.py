"""Generated compliance text must not say more than the evidence supports.

Exports are read by auditors, so their prose is a public claim even though no
documentation page holds it. Two checks: the real ISO 42001 exporter is run over
an unsigned capsule and its output read back, and the modules that write report
prose are searched for the statements that were once there.
"""

from __future__ import annotations

import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from novafabric.compliance.export.examiner import ISO42001Exporter

_SRC = Path(__file__).resolve().parents[2] / "src" / "novafabric"
_PROSE_DIRS = ("compliance", "safetycase", "evidence", "cli")

#: name -> (pattern, a phrasing it exists to catch)
_BANNED: dict[str, tuple[str, str]] = {
    "every run said to be captured or signed": (
        r"captures every|as a signed capsule",
        "NovaFabric captures every AI agent run as a signed capsule.",
    ),
    "capture called deterministic": (
        r"captured deterministically",
        "Runs are captured deterministically.",
    ),
    "a signature called non-repudiation": (
        r"cryptographic non-repudiation",
        "NovaSeal provides cryptographic non-repudiation.",
    ),
    "storage said to enforce immutability": (
        r"adapters[^.]*enforce immutability|immutable records",
        "WORM storage adapters (S3) enforce immutability of evidence.",
    ),
    "an unsigned package called a signed audit trail": (
        r"signed audit trail",
        "The Evidence Bundle ZIP provides a signed audit trail.",
    ),
    "eval suites said to be run by the export or promotion": (
        r"are run at promotion time",
        "Eval suites (GAIA) are run at promotion time.",
    ),
    "a comparison said to have been made": (
        r"Automated replay comparison|re-performance diverged|reproduced the (recorded|sealed) (outcome|capsule)",
        "Re-performance reproduced the recorded outcome.",
    ),
    "exact replay called reproduction": (
        r"faithfully reproducible|is bit-identical|reproduced outcome digest",
        "Replay in 'exact' mode is bit-identical to the sealed capsule.",
    ),
    "a capsule file called sealed": (
        r"sealed capsules?\b[^.]{0,20}recorded|found in sealed capsules|renders sealed facts",
        "This pack is evidence of what the sealed capsule recorded.",
    ),
    "a record called human oversight or an assessment": (
        r"showing human|documenting human review|documenting impact assessment|Human oversight via",
        "Policy enforcement events showing human-in-the-loop decisions",
    ),
}


def _joined(text: str) -> str:
    """Source text with adjacent string literals and line wraps joined."""
    text = re.sub(r"[\"']\s*\n\s*[fr]*[\"']", "", text)
    return re.sub(r"\s+", " ", text)


@pytest.fixture(scope="module")
def iso_package(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Run the real exporter over one unsigned capsule."""
    root = tmp_path_factory.mktemp("iso")
    capsule = root / "capsules" / "run-unsigned"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        yaml.dump({"run_id": "run-unsigned", "created_at": "2026-06-01T00:00:00+00:00"})
    )
    out = ISO42001Exporter(
        data_dir=capsule.parent,
        period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end=datetime(2026, 12, 31, tzinfo=timezone.utc),
    ).export(output_path=root / "iso.zip")
    with zipfile.ZipFile(out) as zf:
        return {name: zf.read(name).decode() for name in zf.namelist()}


def _narratives(package: dict[str, str]) -> dict[str, str]:
    data = json.loads(package["control-narratives.json"])
    return {clause: entry["narrative"] for clause, entry in data.items()}


@pytest.mark.parametrize("claim", sorted(_BANNED))
def test_each_pattern_catches_the_phrasing_it_exists_for(claim: str) -> None:
    pattern, example = _BANNED[claim]
    assert re.search(pattern, example, re.I), claim


@pytest.mark.parametrize("claim", sorted(_BANNED))
def test_no_report_prose_makes_the_claim(claim: str) -> None:
    pattern = _BANNED[claim][0]
    hits = [
        str(path.relative_to(_SRC))
        for folder in _PROSE_DIRS
        for path in (_SRC / folder).rglob("*")
        if path.suffix in {".py", ".yaml"}
        and re.search(pattern, _joined(path.read_text(encoding="utf-8")), re.I)
    ]
    assert not hits, f"{claim}: {hits}"


def test_the_package_says_it_is_not_signed_or_a_certification(
    iso_package: dict[str, str],
) -> None:
    readme = re.sub(r"\s+", " ", iso_package["README.txt"])
    assert "This package is not signed and does not certify conformity." in readme
    assert "not findings about these capsules" in readme


def test_the_narratives_say_signing_is_optional_and_checks_execute_nothing(
    iso_package: dict[str, str],
) -> None:
    narratives = _narratives(iso_package)
    assert "signing is optional" in narratives["6.1"]
    assert "capsule checks that execute nothing" in narratives["8.1"]
    assert "re-run the workload and write a replay capsule" in narratives["8.1"]
    assert "does not prove who signed" in narratives["8.2"]
    assert "Neither is shown to remove everything" in narratives["8.3"]


def test_no_current_surface_gives_the_reporting_date_as_the_sbom_deadline() -> None:
    """CRA (Regulation (EU) 2024/2847): Art. 14 reporting starts 2026-09-11; SBOM duties
    apply from 2027-12-11 (Art. 71(2)). Release notes are history and are not read."""
    root = _SRC.parents[1]
    files = [root / "README.md", root / "ROADMAP.md", root / "llms.txt"]
    files += [p for p in (root / "docs").rglob("*.md") if "releases" not in p.parts]
    files += list(_SRC.rglob("*.py"))
    files += [p for p in (root / "ui" / "dashboard" / "src").rglob("*") if p.suffix in {".tsx", ".ts"}]
    wrong = re.compile(r"(SBOM|CRA)\s+deadline[^|.\n]{0,20}2026-09-11|2026-09-11[^\n]{0,80}SBOM/AIBOM required")
    hits = [str(p.relative_to(root)) for p in files if wrong.search(p.read_text(encoding="utf-8"))]
    assert not hits, hits


def test_the_pccp_package_claims_only_what_it_computed() -> None:
    text = _joined((_SRC / "compliance" / "export" / "examiner.py").read_text(encoding="utf-8"))
    assert "this export runs neither `nova diff` nor a replay" in text
    assert "NovaFabric does not log corrective actions." in text
    assert "Model configuration update" not in text
