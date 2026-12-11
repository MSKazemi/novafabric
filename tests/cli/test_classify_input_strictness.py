"""``nova classify run`` must not drop part of the description it was given.

Exit 1 means "prohibited tier", so a screening script reads exit 0 as "not
prohibited". A misspelled key in ``--input`` was ignored, and a domain written
with spaces or hyphens did not match the vocabulary; both ended in exit 0.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_SYSTEM = (
    "name: cam\n"
    "description: real-time surveillance of a public space\n"
    "use_case_domain: law_enforcement\n"
    "deployment_context: street cameras\n"
)


def _run(tmp_path: Path, text: str) -> tuple[int, str]:
    path = tmp_path / "system.yaml"
    path.write_text(text)
    result = runner.invoke(app, ["classify", "run", "--input", str(path)], env={"COLUMNS": "300"})
    assert result.exception is None or isinstance(result.exception, SystemExit)
    return result.exit_code, result.output


def test_unknown_input_key_is_refused(tmp_path: Path) -> None:
    code, output = _run(tmp_path, _SYSTEM + "uses_biometric: true\n")
    assert code == 2, output
    assert "uses_biometric" in output


def test_invalid_input_value_is_bad_input_not_a_tier(tmp_path: Path) -> None:
    code, output = _run(tmp_path, _SYSTEM + "uses_biometrics: perhaps\n")
    assert code == 2, output
    assert "uses_biometrics" in output


@pytest.mark.parametrize("domain", ["Law Enforcement", "law-enforcement", " law_enforcement "])
def test_domain_spelling_variants_match(domain: str) -> None:
    result = runner.invoke(
        app,
        [
            "classify", "run", "--name", "cam", "--domain", domain,
            "--context", "street cameras",
            "--description", "real-time surveillance of a public space",
            "--biometrics",
        ],
    )
    assert result.exit_code == 1, result.output
