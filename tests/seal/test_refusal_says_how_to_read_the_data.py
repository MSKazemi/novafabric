"""An export with no attestation, refused over a broken seal, still says where the data is.

``export`` (HTML) and ``lineage export-prov`` only render a capsule, so their refusal names
``nova verify`` for the problem and says that the capsule's files stay readable.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

from .test_every_export_checks_the_seal import _damage, _sealed

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / ".novafabric"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)


@pytest.mark.parametrize(
    "command",
    [["export", "{capsule}", "--html"], ["lineage", "export-prov", "{capsule}"]],
)
def test_the_refusal_names_nova_verify_and_the_readable_files(
    tmp_path: Path, command: list[str]
) -> None:
    capsule = _sealed(tmp_path)
    _damage(capsule, "edited-file")
    argv = [part.format(capsule=capsule) for part in command]

    result = runner.invoke(app, argv, env={"COLUMNS": "400"})

    message = " ".join(result.output.split())
    assert result.exit_code == 2, result.output
    assert "nova verify" in message and "stay readable" in message
