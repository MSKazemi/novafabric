"""docs/standards-conformance.md, "Which exporters refuse a broken seal": hold it to the code.

Every export refuses with nothing written. One sealed capsule, edited afterwards, goes to
several of them.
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
        (["export-annex-iv", "--no-pdf", "--deployment-id", "dep-1"], "--output-dir", 1),
        (["export-nis2", "--incident-id", "INC-1"], "--output", 1),
        (["export-hipaa-proof"], "--output", 1),
    ],
)
def test_refused_with_nothing_written(
    edited: Path, tmp_path: Path, command: list[str], option: str, code: int
) -> None:
    out = tmp_path / "out.bin"
    result = runner.invoke(app, [*command, str(edited), option, str(out)])
    assert result.exit_code == code, result.output
    assert not out.exists()


def test_euaiact_export_is_refused(edited: Path, tmp_path: Path) -> None:
    out = tmp_path / "a.json"
    result = runner.invoke(
        app, ["euaiact", "export", "--capsules-dir", str(edited.parent), "-o", str(out)]
    )
    assert result.exit_code == 2, result.output
    assert not out.exists()


@pytest.mark.parametrize(
    "name",
    [
        "export-evidence", "export-nist-rmf", "genai-profile", "export-annex-iv",
        "export-nis2", "export-hipaa-proof", "euaiact export",
    ],
)
def test_the_page_names_each_command(name: str) -> None:
    section = (
        PAGE.read_text()
        .split("### Which exporters refuse a broken seal", 1)[1]
        .split("\n### ", 1)[0]
    )
    assert name in section
