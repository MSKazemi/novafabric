"""A manifest whose ``command`` is not a list must not break the run list or its filter."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.reports import report_run_history  # noqa: E402


def _capsule(tmp_path: Path, command: str) -> None:
    capsule = tmp_path / "runs" / "r1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        f"run_id: r1\nstatus: success\ncreated_at: '2026-12-01T00:00:00Z'\ncommand: {command}\n"
    )


@pytest.mark.parametrize(
    ("command", "words"),
    [("5", ["5"]), ("python x.py", ["python x.py"]), ("{a: 1}", ["{'a': 1}"]), ("[5]", ["5"])],
)
def test_the_list_filter_and_report_take_any_command(
    tmp_path: Path, command: str, words: list[str]
) -> None:
    _capsule(tmp_path, command)
    app = create_app(token="t", capsule_dir=tmp_path / "runs", db_path=tmp_path / "i.db")
    client = TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": "Bearer t"},
        raise_server_exceptions=False,
    )

    response = client.get("/api/runs", params={"q": words[0]})

    assert response.status_code == 200, response.text
    assert [run["command"] for run in response.json()["runs"]] == [words]
    _columns, rows = report_run_history(tmp_path / "runs", agent=words[0])
    assert len(rows) == 1
