"""A null or empty ``run_id`` names no run: every answer about that capsule names its directory.

The run list does. A reader that passed the manifest's value on answered ``None`` or nothing
for the same run.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.compliance.euaiact import EuAiActExporter  # noqa: E402
from novafabric.compliance.export.annex_iv import AnnexIVExporter  # noqa: E402
from novafabric.compliance.export.examiner import ISO42001Exporter  # noqa: E402
from novafabric.diff._engine import DiffEngine  # noqa: E402
from novafabric.replay._engine import ReplayEngine  # noqa: E402
from novafabric.replay._flags import ReplayFlags  # noqa: E402
from novafabric.serve.app import create_app as serve_app  # noqa: E402
from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app as server_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.pagination import encode_cursor  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
NAME = "01ARZ3NDEKTSV4RRFFQ69G5FAV"

LINES = pytest.mark.parametrize("line", ["run_id: null", "run_id: ''"], ids=["null", "empty"])


def _capsule(store: Path, line: str, name: str = NAME) -> Path:
    capsule = store / name
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        f"{line}\n"
        "schema_version: 0.1.0\n"
        "status: success\n"
        "created_at: '2026-06-01T10:00:00Z'\n"
        "command: [python, -V]\n",
        encoding="utf-8",
    )
    (capsule / "env.lock").write_text(yaml.safe_dump({"schema_version": "0.1.0"}))
    (capsule / "replay.yaml").write_text(yaml.safe_dump({"schema_version": "0.1.0"}))
    for stream in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl"):
        (capsule / stream).write_text("")
    (capsule / "redaction-proof.json").write_text(json.dumps({"findings": []}))
    return capsule


@LINES
def test_the_run_detail_names_the_directory(tmp_path: Path, line: str) -> None:
    _capsule(tmp_path / "capsules", line)
    app = serve_app(token=TOKEN, capsule_dir=tmp_path / "capsules", db_path=tmp_path / "r.db")
    client = TestClient(app, raise_server_exceptions=False)

    answer = client.get(f"/api/runs/{NAME}", headers=HEADERS)

    assert answer.status_code == 200, answer.text
    assert answer.json()["run_id"] == NAME
    # The manifest is answered as the file has it.
    assert answer.json()["manifest"]["run_id"] == yaml.safe_load(line)["run_id"]


@LINES
@pytest.mark.parametrize(
    "url",
    [f"/v0/capsules/{NAME}", f"/v0/capsules?cursor={encode_cursor(0)}", "/v0/capsules"],
    ids=["detail", "offset-page", "keyset-page"],
)
def test_the_server_names_the_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, url: str
) -> None:
    store = tmp_path / "store"
    _capsule(store, line)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    app = server_app(ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store

    answer = TestClient(app, raise_server_exceptions=False).get(url)

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert [run["run_id"] for run in body.get("items", [body])] == [NAME]


@LINES
def test_the_article_12_record_names_the_directory(tmp_path: Path, line: str) -> None:
    _capsule(tmp_path, line)
    assert [r["run_id"] for r in EuAiActExporter(tmp_path).export()] == [NAME]


@LINES
def test_the_iso_42001_references_name_the_directory(tmp_path: Path, line: str) -> None:
    capsule = _capsule(tmp_path, line)
    data = yaml.safe_load((capsule / "capsule.yaml").read_text())
    period = [(capsule, data, datetime(2026, 6, 1, tzinfo=timezone.utc))]

    assert ISO42001Exporter._evidence_refs(period) == [f"capsule:{NAME}"]
    assert [entry["run_id"] for entry in ISO42001Exporter._index(period)] == [NAME]


@LINES
def test_the_annex_iv_document_names_the_directory(tmp_path: Path, line: str) -> None:
    capsule = _capsule(tmp_path, line)

    document = AnnexIVExporter().build_annex_iv_document("d", capsule)

    refs = {ref for element in document.elements for ref in element.evidence_refs}
    assert f"capsule:{NAME}" in refs
    assert "capsule:None" not in refs


@LINES
@pytest.mark.parametrize(
    "flags",
    [ReplayFlags(mode="forensic"), ReplayFlags(dry_run=True), ReplayFlags(mode="mocked")],
    ids=["forensic", "dry-run", "mocked"],
)
def test_a_replay_names_the_directory(tmp_path: Path, line: str, flags: ReplayFlags) -> None:
    capsule = _capsule(tmp_path, line)

    result = ReplayEngine(capsule, flags, base_dir=tmp_path / "replays").run()

    assert result.replay_of_run_id == NAME


@LINES
def test_a_diff_names_the_directories(tmp_path: Path, line: str) -> None:
    a = _capsule(tmp_path, line)
    b = _capsule(tmp_path, line, "01BX5ZZKBKACTAV9WEVGEMMVRZ")

    report = DiffEngine().compare(a, b)

    assert (report.run_a_id, report.run_b_id) == (a.name, b.name)
