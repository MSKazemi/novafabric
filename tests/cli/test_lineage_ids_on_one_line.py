"""An id with a newline does not start a line of its own in lineage text output."""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge

_REF = "a\nFORGED"


@pytest.mark.parametrize(
    "command",
    [
        ["root-cause", "v"],
        ["replay-chain", "v"],
        ["provenance", "v"],
        ["blast-radius", _REF],
        ["time-travel", "v", "--asof", "2099-01-01T00:00:00Z"],
    ],
)
def test_newline_in_an_id_is_shown_as_an_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    db = tmp_path / "registry.db"
    LineageStore(db_path=db).insert_edge(
        LineageEdge(
            edge_type="replayed_from",
            source={"kind": "run", "run_id": "v"},
            target={"kind": "run", "run_id": _REF, "status": "failed", "error": "x\nFORGED"},
            confidence="declared",
            capsule_run_id="v",
        )
    )
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    result = CliRunner().invoke(app, ["lineage", *command])
    assert result.exit_code == 0, result.output
    assert "a\\nFORGED" in result.output
    lines = result.output.splitlines()
    assert not [ln for ln in lines if ln.lstrip(" \u2502\u2503\u2514\u251c\u2500").startswith("FORGED")]
