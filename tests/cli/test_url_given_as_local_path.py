"""A URL given where a local path is expected is refused, not used as a file name."""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

_SECRET = "pw-" + "do-not-print"
_URL = f"postgresql://reader:{_SECRET}@db.invalid/nova"


@pytest.mark.parametrize(
    ("args", "env"),
    [
        (["search", "anything", "--db-path", _URL], {}),
        (["search", "anything"], {"NOVAFABRIC_DB_PATH": _URL}),
        (["search", "--reindex", "--capsule-dir", _URL], {}),
    ],
)
def test_search_refuses_a_url_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], env: dict[str, str],
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    result = CliRunner().invoke(
        app, args, env={"NOVAFABRIC_HOME": str(tmp_path / "home"), "COLUMNS": "200", **env},
    )
    assert result.exit_code == 2, result.output
    assert "not a URL" in result.output
    assert _SECRET not in result.output
    assert list(work.iterdir()) == []
