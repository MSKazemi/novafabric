"""A manifest value that no answer can carry never breaks a list, a page or an export.

YAML reads ``!!binary`` as bytes, and a long hexadecimal number as an integer that
``str()`` and JSON refuse.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.cli.main import app as cli  # noqa: E402
from novafabric.compliance.euaiact import EuAiActExporter  # noqa: E402
from novafabric.registry.runs_cache import build_runs_index  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
HUGE = "0x1" + "0" * 5000
BINARY = "!!binary /w=="
FIELDS = (
    "run_id",
    "status",
    "created_at",
    "finished_at",
    "duration_ms",
    "exit_code",
    "model_call_count",
    "command",
    "novafabric_version",
)
CASES = pytest.mark.parametrize(
    ("field", "value"),
    [(field, value) for value in (HUGE, BINARY) for field in FIELDS],
    ids=[f"{kind}-{field}" for kind in ("huge", "binary") for field in FIELDS],
)


def _store(tmp_path: Path, field: str, value: str) -> Path:
    base = tmp_path / "capsules"
    for run_id in ("good", "odd"):
        (base / run_id).mkdir(parents=True)
        manifest = {"run_id": run_id, "status": "ok", "created_at": "'2026-01-02T10:00:00Z'"}
        if run_id == "odd":
            manifest[field] = f"[{value}]" if field == "command" else value
        text = "".join(f"{key}: {item}\n" for key, item in manifest.items())
        (base / run_id / "capsule.yaml").write_text(text, encoding="utf-8")
    return base


def _client(base: Path, database: Path) -> TestClient:
    application = create_app(token=TOKEN, capsule_dir=base, db_path=database)
    return TestClient(application, raise_server_exceptions=False)


def _listed(client: TestClient, url: str, key: str) -> int:
    answer = client.get(url, headers=HEADERS)
    assert answer.status_code == 200, f"{url}: {answer.status_code}"
    return len(answer.json()[key])


@CASES
def test_with_an_index(tmp_path: Path, field: str, value: str) -> None:
    base = _store(tmp_path, field, value)
    database = tmp_path / "registry.db"
    conn = get_connection(database)
    try:
        init_schema(conn)
        build_runs_index(base, conn)
        conn.commit()
    finally:
        conn.close()
    client = _client(base, database)

    assert _listed(client, "/api/runs", "runs") == 2
    assert _listed(client, "/api/reports/run-history", "rows") == 2
    assert client.get("/api/runs/odd", headers=HEADERS).status_code == 200
    export = client.post("/api/compliance/euaiact/export", json={}, headers=HEADERS)
    assert export.status_code == 200, export.text
    assert export.json()["count"] == 2


@CASES
def test_with_no_index(tmp_path: Path, field: str, value: str) -> None:
    client = _client(_store(tmp_path, field, value), tmp_path / "none.db")

    assert _listed(client, "/api/runs", "runs") == 2
    assert _listed(client, "/api/reports/run-history", "rows") == 2


@CASES
def test_the_export_command_writes_every_run(tmp_path: Path, field: str, value: str) -> None:
    base = _store(tmp_path, field, value)
    out = tmp_path / "export.json"
    result = CliRunner().invoke(
        cli, ["euaiact", "export", "--capsules-dir", str(base), "--output", str(out)]
    )
    assert result.exit_code == 0, result.output
    assert out.read_text(encoding="utf-8").count('"logging_event_type') >= 2


@pytest.mark.parametrize(
    ("field", "value"),
    [("status", BINARY), ("run_id", HUGE), ("created_at", HUGE)],
    ids=["binary-status", "huge-run-id", "huge-created-at"],
)
def test_the_export_names_the_value_it_could_not_write(
    tmp_path: Path, field: str, value: str
) -> None:
    records = EuAiActExporter(_store(tmp_path, field, value)).export()

    json.dumps(records, allow_nan=False)
    odd = records[1]
    assert field in odd["manifest_error"]
    assert odd["run_id"] == "odd"
