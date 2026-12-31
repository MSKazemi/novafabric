"""With ``--json``, a command that fails writes nothing to stdout: the error is on stderr."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova-home"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "registry.db"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)


@pytest.mark.parametrize(
    "command",
    [
        ["annotate", "queue", "show", "absent"],
        ["label", "get", "absent", "production"],
        ["ledger", "verify", "absent"],
        ["prompt", "get", "absent"],
        ["prompt", "history", "absent"],
        ["retention", "explain", "absent", "--registry", "absent"],
        ["safety-case", "verify", "absent", "--capsule", "absent"],
        ["session", "show", "absent"],
        ["pii", "status", "absent"],
    ],
    ids=lambda c: " ".join(c[:2]),
)
def test_a_failed_json_read_leaves_stdout_empty(command: list[str]) -> None:
    result = runner.invoke(app, [*command, "--json"])

    assert result.exit_code != 0
    assert result.stdout == ""
    assert result.stderr.strip()
