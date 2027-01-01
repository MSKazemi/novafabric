"""The ISO 42001 audit-period export names every capsule it cannot place in the period.

A capsule with no usable ``created_at`` used to be left out without a word, so the
package read as if it covered the whole store.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.compliance.export.examiner import ISO42001Exporter
from novafabric.serve.app import create_app

LOGGER = "novafabric.compliance.export.examiner"
TOKEN = "omitted-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
PERIOD = "2026-01-01/2026-12-31"


def _capsule(store: Path, name: str, text: str, filename: str = "capsule.yaml") -> Path:
    directory = store / name
    directory.mkdir(parents=True)
    (directory / filename).write_text(text, encoding="utf-8")
    return directory


def _manifest(name: str, **fields: Any) -> str:
    return yaml.safe_dump({"run_id": name, **fields})


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    root = tmp_path / "runs"
    _capsule(root, "run-in", _manifest("run-in", created_at="2026-03-01T10:00:00Z"))
    _capsule(root, "run-out", _manifest("run-out", created_at="2024-03-01T10:00:00Z"))
    _capsule(root, "run-undated", _manifest("run-undated"))
    _capsule(root, "run-garbled", _manifest("run-garbled", created_at="last tuesday"))
    _capsule(root, "run-listdoc", "- not\n- a mapping\n")
    _capsule(root, "run-empty", "")
    _capsule(root, "run-jsononly", "{}", filename="capsule.json")
    (root / "not-a-capsule").mkdir()
    return root


OMITTED = {
    "run-empty": "capsule.yaml is not a YAML mapping",
    "run-garbled": "created_at is not an ISO 8601 time",
    "run-jsononly": "no capsule.yaml",
    "run-listdoc": "capsule.yaml is not a YAML mapping",
    "run-undated": "no created_at",
}


def _export(store: Path, out: Path) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    ISO42001Exporter(
        data_dir=store,
        period_start=datetime(2026, 1, 1, tzinfo=timezone.utc),
        period_end=datetime(2026, 12, 31, tzinfo=timezone.utc),
    ).export(output_path=out)
    with zipfile.ZipFile(out) as zf:
        return (
            json.loads(zf.read("iso42001-evidence.json")),
            json.loads(zf.read("capsule-index.json")),
            zf.read("README.txt").decode(),
        )


def test_every_omitted_capsule_is_named(store: Path, tmp_path: Path) -> None:
    package, index, readme = _export(store, tmp_path / "iso.zip")

    assert [e["run_id"] for e in index] == ["run-in"]
    assert package["capsule_count"] == 1
    assert package["omitted_capsules"] == [
        {"capsule_id": name, "reason": reason} for name, reason in OMITTED.items()
    ]
    assert "5 capsule(s)" in readme
    assert "omitted_capsules" in readme


def test_a_folder_of_records_with_no_manifest_is_named(store: Path, tmp_path: Path) -> None:
    (store / "run-records").mkdir()
    (store / "run-records" / "model-calls.jsonl").write_text("{}\n", encoding="utf-8")

    package, _index, _readme = _export(store, tmp_path / "iso.zip")

    assert {"capsule_id": "run-records", "reason": "no capsule.yaml"} in (
        package["omitted_capsules"]
    )


def test_nothing_is_added_when_nothing_is_omitted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "runs"
    _capsule(root, "run-in", _manifest("run-in", created_at="2026-03-01T10:00:00Z"))
    _capsule(root, "run-out", _manifest("run-out", created_at="2024-03-01T10:00:00Z"))
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        package, _index, readme = _export(root, tmp_path / "iso.zip")

    assert "omitted_capsules" not in package
    assert "omitted_capsules" not in readme
    assert [r for r in caplog.records if r.name == LOGGER and r.levelno >= logging.WARNING] == []


def test_one_warning_per_export_with_the_count_and_the_first_ids(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "runs"
    for n in range(8):
        _capsule(root, f"run-{n}", _manifest(f"run-{n}"))
    # One capsule in the period: with none, the export is refused.
    _capsule(root, "run-in", _manifest("run-in", created_at="2026-03-01T10:00:00Z"))
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        package, _index, _readme = _export(root, tmp_path / "iso.zip")

    assert len(package["omitted_capsules"]) == 8  # the list is never cut
    (warning,) = [r for r in caplog.records if r.name == LOGGER and r.levelno >= logging.WARNING]
    message = warning.getMessage()
    assert "8 capsule(s)" in message
    assert "run-0, run-1, run-2, run-3, run-4 and 3 more" in message


def test_a_manifest_that_is_not_yaml_is_named_as_omitted(
    store: Path, tmp_path: Path
) -> None:
    _capsule(store, "run-broken", "created_at: [unclosed\n")
    package, index, _readme = _export(store, tmp_path / "iso.zip")

    assert {
        "capsule_id": "run-broken",
        "reason": "capsule.yaml cannot be read as YAML",
    } in package["omitted_capsules"]
    assert "run-broken" not in json.dumps(index)


def test_the_cli_says_so_on_stderr(store: Path, tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("NOVAFABRIC_")}
    result = subprocess.run(
        [
            sys.executable, "-c", "from novafabric.cli.main import app; app()",
            "export-examiner", "iso42001", "--data-dir", str(store),
            "--period", PERIOD, "--output", str(tmp_path / "iso.zip"),
        ],
        capture_output=True, text=True, timeout=120, env=env, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "5 capsule(s)" in result.stderr
    assert "run-undated" in result.stderr


def _post(store: Path, tmp_path: Path) -> dict[str, Any]:
    client = TestClient(create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "r.db"))
    response = client.post(
        "/api/compliance/examiner/iso42001",
        headers=HEADERS,
        json={"run_id": "run-in", "period": PERIOD},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_the_server_route_reports_the_omissions(store: Path, tmp_path: Path) -> None:
    body = _post(store, tmp_path)

    assert [e["capsule_id"] for e in body["omitted_capsules"]] == list(OMITTED)
    # The dashboard shows ``note``, so it says so there too.
    assert "5 capsule(s)" in body["note"]
    assert "run-empty" in body["note"]
    assert str(store) not in json.dumps(body)


def test_the_server_route_adds_nothing_when_nothing_is_omitted(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    _capsule(root, "run-in", _manifest("run-in", created_at="2026-03-01T10:00:00Z"))
    body = _post(root, tmp_path)

    assert "omitted_capsules" not in body
    assert "not in it" not in body["note"]
