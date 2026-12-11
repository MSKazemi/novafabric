"""``POST /api/runs/{run_id}/redact`` refuses a prior proof it cannot use.

Rewriting such a proof would drop whatever it recorded, ``unsafe_skips``
included, so the route answers 409 and changes nothing, as ``nova redact`` does.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _snapshot(cap: Path) -> dict[str, bytes]:
    return {str(p.relative_to(cap)): p.read_bytes() for p in cap.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "prior",
    [
        "{not json",
        "[]",
        json.dumps({"unsafe_skips": [{"rule_id": "r"}]}),
        json.dumps({"findings": [], "unsafe_skips": "none"}),
        None,  # a directory sits where the proof should be
    ],
    ids=["not-json", "not-an-object", "no-findings", "skips-not-a-list", "directory"],
)
def test_unusable_prior_proof_is_refused_and_nothing_is_written(
    tmp_path: Path, prior: str | None
) -> None:
    cap = tmp_path / "runs" / "run-1"
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text("run_id: run-1\n")
    # A line the scanner would rewrite, so "nothing written" covers the scan too.
    (cap / "trace.jsonl").write_text(json.dumps({"k": "AKIA" + "ABCDEFGHIJKLMNOP"}) + "\n")
    if prior is None:
        (cap / "redaction-proof.json").mkdir()
    else:
        (cap / "redaction-proof.json").write_text(prior)
    before = _snapshot(cap)

    app = create_app(
        token=TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        response = client.post("/api/runs/run-1/redact", headers=HEADERS, json={"confirmed": True})

    assert response.status_code == 409, response.text
    assert "redaction-proof.json" in response.json()["detail"]
    assert _snapshot(cap) == before
