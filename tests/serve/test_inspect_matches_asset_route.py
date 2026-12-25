"""``nova inspect`` and the dashboard's asset route resolve an asset reference the same way."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.main import app as nova_app  # noqa: E402
from novafabric.registry.service import register_asset  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.spec.validator import validate_spec  # noqa: E402

TOKEN = "inspect-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def test_an_unknown_version_is_refused_the_same_way_in_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "r.db"))
    monkeypatch.setenv("COLUMNS", "200")
    spec = Path(__file__).resolve().parents[1] / "fixtures/valid_agent.yaml"
    register_asset(validate_spec(spec), spec, db_path=tmp_path / "r.db")
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=tmp_path, db_path=tmp_path / "r.db", static_dir=None)
    )

    known_cli = CliRunner().invoke(nova_app, ["inspect", "kube-rca-agent@v1.0.0"])
    known = client.get("/api/assets/kube-rca-agent/v1.0.0", headers=HEADERS)
    assert known_cli.exit_code == 0, known_cli.output
    assert known.status_code == 200, known.text
    assert known.json()["version"] == "v1.0.0"
    assert "kube-rca-agent@v1.0.0" in known_cli.output

    unknown_cli = CliRunner().invoke(nova_app, ["inspect", "kube-rca-agent@9.9.9"])
    unknown = client.get("/api/assets/kube-rca-agent/9.9.9", headers=HEADERS)
    refusal = "Asset 'kube-rca-agent@9.9.9' not found."
    assert (unknown_cli.exit_code, unknown_cli.output.strip()) == (1, refusal)
    assert (unknown.status_code, unknown.json()["detail"]) == (404, refusal)
