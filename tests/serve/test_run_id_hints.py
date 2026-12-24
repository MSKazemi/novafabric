"""Where the product suggests NOVAFABRIC_GLOBAL_RUN_ID, it says what works.

`nova capture` puts that ID on its `--emit-spool` events and not in the capsule
(`tests/capture/test_distributed_variables_not_recorded.py`), so a suggested
command without the flag would do nothing with the ID.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.serve.app import create_app

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "ui" / "dashboard" / "src"
SUGGESTION = re.compile(r"NOVAFABRIC_GLOBAL_RUN_ID=\S+ nova capture(?P<rest>[^`\"'\n]*)")


def test_the_help_says_where_the_id_goes() -> None:
    for command in (["new-run-id"], ["run", "new-run-id"]):
        result = CliRunner().invoke(app, [*command, "--help"], env={"COLUMNS": "200"})
        assert result.exit_code == 0, result.output
        text = " ".join(result.output.split())
        assert "puts that ID on its --emit-spool events, not in the capsule" in text, command


def test_the_server_answer_says_where_the_id_goes(tmp_path: Path) -> None:
    token = "t" * 32
    server = create_app(
        capsule_dir=tmp_path, token=token, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(server) as client:
        answer = client.get(
            "/api/admin/new-run-id",
            headers={"Host": "localhost", "Authorization": f"Bearer {token}"},
        ).json()
    assert answer["cli_cmd"] == (
        f"NOVAFABRIC_GLOBAL_RUN_ID={answer['run_id']} nova capture --emit-spool ..."
    )
    assert "--emit-spool events" in answer["note"]
    assert "does not record it in the capsule" in answer["note"]


def test_no_dashboard_command_suggests_the_id_without_the_flag() -> None:
    found = [
        (path.name, match["rest"])
        for path in sorted(DASHBOARD.rglob("*.ts*"))
        for match in SUGGESTION.finditer(path.read_text(encoding="utf-8"))
    ]
    assert "NewRunIdPanel.tsx" in {name for name, _ in found}
    assert [item for item in found if "--emit-spool" not in item[1]] == []
