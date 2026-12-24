"""The dry-run report is UTF-8 whatever the server's locale, and a damaged one is no 500."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.main import app as nova  # noqa: E402
from novafabric.replay._engine import ReplayEngine  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "report-encoding-" + "token-0123456789abcdefABCDEF"
RUN = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


@pytest.fixture
def latin1_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    """Text files opened without an encoding use Latin-1, as under an ISO-8859-1 locale."""
    write, read = Path.write_text, Path.read_text

    def write_text(self: Path, data: str, encoding: str | None = None, **kw: Any) -> int:
        return write(self, data, encoding=encoding or "latin-1", **kw)

    def read_text(self: Path, encoding: str | None = None, **kw: Any) -> str:
        return read(self, encoding=encoding or "latin-1", **kw)

    monkeypatch.setattr(Path, "write_text", write_text)
    monkeypatch.setattr(Path, "read_text", read_text)


def _run(tmp_path: Path, tool: str) -> Path:
    cdir = tmp_path / "runs" / RUN
    cdir.mkdir(parents=True)
    manifest = f"run_id: {RUN}\nexit_code: 0\nstatus: success\n"
    (cdir / "capsule.yaml").write_text(manifest, encoding="utf-8")
    call = {"tool_name": tool, "call_id": "c1", "arguments": {}}
    (cdir / "tool-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    return cdir


def _dry_run(tmp_path: Path) -> dict[str, Any]:
    served = create_app(
        capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db", token=TOKEN
    )
    answer = TestClient(
        served, base_url="http://127.0.0.1", raise_server_exceptions=False
    ).post(
        f"/api/runs/{RUN}/replay/dry-run",
        json={"confirmed": True},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert answer.status_code == 200, answer.text
    result: dict[str, Any] = answer.json()["result"]
    return result


@pytest.mark.usefixtures("latin1_locale")
def test_a_non_ascii_tool_name_is_reported_under_a_latin1_locale(tmp_path: Path) -> None:
    _run(tmp_path, "caff\u00e8")

    assert "caff\u00e8" in _dry_run(tmp_path)["dry_run_report"]


@pytest.mark.usefixtures("latin1_locale")
def test_the_command_line_prints_the_name_under_a_latin1_locale(tmp_path: Path) -> None:
    cdir = _run(tmp_path, "caff\u00e8")

    result = CliRunner().invoke(
        nova, ["replay", str(cdir), "--dry-run", "--output-dir", str(tmp_path / "out")]
    )

    assert "caff\u00e8" in result.output, result.output


def test_a_tool_name_that_utf8_cannot_hold_is_escaped(tmp_path: Path) -> None:
    _run(tmp_path, "caff\ud800")

    assert r"caff\ud800" in _dry_run(tmp_path)["dry_run_report"]


def test_a_report_that_is_not_utf8_is_left_out_and_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(tmp_path, "t")
    run = ReplayEngine.run

    def damaged(self: ReplayEngine) -> Any:
        result = run(self)
        (tmp_path / "runs" / result.replay_id / "dry_run_report.txt").write_bytes(b"caff\xe8")
        return result

    monkeypatch.setattr(ReplayEngine, "run", damaged)
    result = _dry_run(tmp_path)

    assert "dry_run_report" not in result
    assert result["dry_run_report_omitted"] == "dry_run_report.txt is not UTF-8 text"
