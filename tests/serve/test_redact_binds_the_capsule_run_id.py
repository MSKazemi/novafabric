"""``POST /api/runs/{run_id}/redact`` writes a proof bound to the capsule's run id.

The route bound it to the URL segment, which is the directory name. On a renamed
capsule directory that made a proof ``nova assure`` reports as another run's.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _redact(tmp_path: Path, manifest: dict[str, str]) -> dict[str, str]:
    cap = tmp_path / "runs" / "renamed-run"
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    (cap / "trace.jsonl").write_text(json.dumps({"span_id": "s1"}) + "\n")
    app = create_app(
        token=TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/runs/renamed-run/redact", headers=HEADERS, json={"confirmed": True}
        )
    assert response.status_code == 200, response.text
    proof: dict[str, str] = json.loads((cap / "redaction-proof.json").read_text())
    return proof


def test_redact_on_a_renamed_directory_keeps_the_proof_bound(tmp_path: Path) -> None:
    proof = _redact(tmp_path, {"run_id": "01ORIGINALRUN"})
    assert proof["capsule_run_id"] == "01ORIGINALRUN"


def test_falling_back_to_the_directory_name_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="novafabric.serve.app"):
        proof = _redact(tmp_path, {})
    assert proof["capsule_run_id"] == "renamed-run"
    assert "no usable run_id" in caplog.text
