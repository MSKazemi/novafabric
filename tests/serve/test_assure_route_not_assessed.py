"""``GET /api/assure`` carries what was not assessed, and no verdict on an error."""

from __future__ import annotations

from pathlib import Path

import pytest
from assurance_challenge import corpus
from assure.test_assure_never_passes_without_evidence import RUN, _capsule
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app as cli
from novafabric.serve.app import create_app

TOKEN = "test-token-assure-gaps"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _get(tmp_path: Path, **files: str) -> dict[str, object]:
    cap = _capsule(tmp_path, **files)
    base = tmp_path / "capsules"
    base.mkdir()
    cap.rename(base / RUN)
    app = create_app(
        capsule_dir=base, token=TOKEN, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        response = client.get(f"/api/assure/{RUN}", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, dict)
    return body


def test_the_route_names_what_was_not_assessed(tmp_path: Path) -> None:
    body = _get(tmp_path)
    assert body["overall_status"] == "PASS"
    assert "LLM01" in body["not_assessed"]  # type: ignore[operator]
    assert body["skip_count"] == len(body["not_assessed"])  # type: ignore[arg-type]


def test_an_unusable_evidence_file_gives_an_error_and_no_verdict(tmp_path: Path) -> None:
    body = _get(tmp_path, redaction_proof__json="{not json")
    assert body["ok"] is False
    assert body["error"]
    assert "overall_status" not in body


def test_the_route_fails_a_sealed_capsule_that_was_edited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI and the dashboard route give the same integrity verdict."""
    home = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    assert CliRunner().invoke(cli, ["seal", "init", "--home", str(home)]).exit_code == 0
    base = tmp_path / "capsules"
    cap = base / RUN
    corpus.seal(cap, corpus.write(cap, corpus.files(), corpus.manifest(run_id=RUN)))
    (cap / "trace.jsonl").write_text(corpus.jsonl({"span_id": "other"}))
    app = create_app(
        capsule_dir=base, token=TOKEN, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        body = client.get(f"/api/assure/{RUN}", headers=AUTH).json()
    assert body["integrity"] == "digest_mismatch"
    assert body["overall_status"] == "FAIL"
