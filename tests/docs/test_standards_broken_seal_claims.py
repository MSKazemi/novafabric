"""docs/standards-conformance.md, "Which exporters refuse a broken seal": hold it to the code.

The page sorts the exporters into two kinds: refused with nothing written, and written with the
verified labels demoted and a ``seal_status``. One sealed capsule, edited afterwards, goes to each.
`export-evidence` is held to the same claim by tests/evidence/test_bundle_refuses_broken_seal.py (it needs a complete capsule).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from compliance.export.test_seal_invalid_is_refused import _damage, _sealed_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app

PAGE = Path(__file__).resolve().parents[2] / "docs" / "standards-conformance.md"
runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / ".novafabric"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)


@pytest.fixture
def edited(tmp_path: Path) -> Path:
    cap = _sealed_capsule(tmp_path, "cap")
    _damage(cap, "edit-stream", tmp_path)
    return cap


@pytest.mark.parametrize(
    "command,option,code",
    [
        (["export-nist-rmf"], "--output", 1),
        (["export-compliance", "genai-profile"], "--out", 1),
        (["export-c2pa"], "--output", 1),
        (["export-rocrate"], "--out", 2),
    ],
)
def test_refused_with_nothing_written(
    edited: Path, tmp_path: Path, command: list[str], option: str, code: int
) -> None:
    out = tmp_path / "out.bin"
    result = runner.invoke(app, [*command, str(edited), option, str(out)])
    assert result.exit_code == code, result.output
    assert not out.exists()


def _annex_iv(cap: Path, tmp_path: Path, name: str) -> str:
    out = tmp_path / name
    result = runner.invoke(
        app,
        [
            "export-annex-iv",
            str(cap),
            "--output-dir",
            str(out),
            "--no-pdf",
            "--deployment-id",
            "dep-1",
        ],
    )
    assert result.exit_code == 0, result.output
    return "".join(p.read_text() for p in sorted(out.rglob("*.json*")))


def _nis2(cap: Path, tmp_path: Path, name: str) -> str:
    out = tmp_path / name
    result = runner.invoke(
        app, ["export-nis2", str(cap), "--output", str(out), "--incident-id", "INC-1"]
    )
    assert result.exit_code == 0, result.output
    return out.read_text()


def test_written_with_the_verified_labels_demoted(tmp_path: Path) -> None:
    # A command gives Annex IV something to verify before the edit.
    cap = _sealed_capsule(tmp_path, "cap", manifest_extra={"command": "python agent.py"})
    assert '"capsule_verified"' in _annex_iv(cap, tmp_path, "before.json")
    _damage(cap, "edit-stream", tmp_path)
    after = _annex_iv(cap, tmp_path, "after.json")
    assert '"capsule_verified"' not in after
    assert '"unverifiable"' in after


def test_the_nis2_report_is_written_and_vouches_for_nothing(tmp_path: Path) -> None:
    cap = _sealed_capsule(tmp_path, "cap")
    _damage(cap, "edit-stream", tmp_path)
    after = _nis2(cap, tmp_path, "after.json")
    assert '"capsule_verified"' not in after
    assert '"seal_status": "digest_mismatch"' in after


@pytest.mark.parametrize(
    "command,option",
    [
        (["export-hipaa-proof"], "--output"),
        (["euaiact", "export"], None),
    ],
)
def test_written_with_a_seal_status(
    edited: Path, tmp_path: Path, command: list[str], option: str | None
) -> None:
    out = tmp_path / "out.json"
    argv = (
        [*command, str(edited), option, str(out)]
        if option
        else [*command, "--capsules-dir", str(edited.parent), "-o", str(out)]
    )
    result = runner.invoke(app, argv)
    assert result.exit_code == 0, result.output
    assert '"seal_status": "digest_mismatch"' in out.read_text()


@pytest.mark.parametrize(
    "name",
    [
        "export-evidence", "export-blob", "export-rocrate", "export-c2pa",
        "export-examiner bagit", "attest-replay", "export-system-card",
        "export-nist-rmf", "genai-profile", "export-annex-iv", "export-nis2",
        "export-hipaa-proof", "euaiact export", "export-ropa", "export-examiner pccp",
        "build_art12_report", "export-aibom", "lineage export-prov",
    ],
)
def test_the_page_names_each_command(name: str) -> None:
    section = (
        PAGE.read_text()
        .split("### Which exporters refuse a broken seal", 1)[1]
        .split("\n### ", 1)[0]
    )
    assert name in section
