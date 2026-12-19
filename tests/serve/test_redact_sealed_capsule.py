"""``POST /api/runs/{run_id}/redact`` refuses a sealed capsule and changes nothing.

Rewriting ``redaction-proof.json`` (or a file the scan redacts) would break the
seal, which holds one SHA-256 per evidence file. The route has no override; the
operator uses ``nova redact --force-unseal`` on purpose.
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


def _post(tmp_path: Path, cap: Path):  # type: ignore[no-untyped-def]
    app = create_app(
        token=TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        return client.post("/api/runs/run-1/redact", headers=HEADERS, json={"confirmed": True})


def _capsule(tmp_path: Path, *, sealed: bool) -> Path:
    cap = tmp_path / "runs" / "run-1"
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text("run_id: run-1\n")
    (cap / "redaction-proof.json").write_text(
        json.dumps({"findings": [], "unsafe_skips": [], "proof_id": "original"})
    )
    (cap / "trace.jsonl").write_text(json.dumps({"k": "AKIA" + "ABCDEFGHIJKLMNOP"}) + "\n")
    if sealed:
        (cap / ".seal").mkdir()
        (cap / ".seal" / "manifest.dsse").write_text("{}")
    return cap


def test_a_sealed_capsule_is_refused_with_409_and_nothing_is_written(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, sealed=True)
    before = _snapshot(cap)
    response = _post(tmp_path, cap)
    assert response.status_code == 409, response.text
    assert "sealed" in response.json()["detail"]
    assert _snapshot(cap) == before


def _get(tmp_path: Path, cap: Path, method: str, url: str):  # type: ignore[no-untyped-def]
    app = create_app(
        token=TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        return client.request(method, url, headers=HEADERS)


@pytest.mark.parametrize("sealed", [True, False])
def test_the_run_list_says_which_runs_are_sealed(tmp_path: Path, sealed: bool) -> None:
    """The dashboard disables its redact button from these fields."""
    cap = _capsule(tmp_path, sealed=sealed)
    [row] = _get(tmp_path, cap, "GET", "/api/runs").json()["runs"]
    # The stand-in .seal here does not verify, so the run is not called sealed.
    expected = (None, True) if sealed else (None, None)
    assert (row.get("sealed"), row.get("seal_invalid")) == expected


def test_verify_reports_a_recorded_unseal(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, sealed=False)
    event = {
        "unsealed_at": "2026-12-18T05:00:00Z",
        "unsealed_by": "alice",
        "reason": "leaked key",
        "command": "nova redact",
        "seal_moved_to": ".seal.unsealed-20261218T050000Z",
        "seal_verified_before_removal": True,
    }
    (cap / "unseal-record.json").write_text(json.dumps({"events": [event]}))
    data = _get(tmp_path, cap, "POST", "/api/runs/run-1/verify").json()
    assert (data["sealed"], data["unsealed"]) == (False, True)
    assert data["unseal"]["reason"] == "leaked key"
    assert "removed on purpose" in data["message"]
    assert data["not_covered_by_seal"] is None


def test_an_unsealed_capsule_is_still_rescanned(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, sealed=False)
    response = _post(tmp_path, cap)
    assert response.status_code == 200, response.text
    assert json.loads((cap / "redaction-proof.json").read_text())["proof_id"] != "original"


def test_verify_reports_a_removed_seal_with_no_record(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, sealed=False)
    (cap / ".seal.unsealed-20261218T050000Z").mkdir()
    data = _get(tmp_path, cap, "POST", "/api/runs/run-1/verify").json()
    assert (data["sealed"], data["unsealed"], data["inconsistent"]) == (False, True, True)
    assert data["kept_seals"] == [".seal.unsealed-20261218T050000Z"]
    assert data["unseal"] is None
    assert "does not explain" in data["message"]


def test_verify_never_calls_a_dangling_seal_link_unsealed(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, sealed=False)
    (cap / ".seal").symlink_to("nowhere")
    app = create_app(
        token=TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        response = client.post("/api/runs/run-1/verify", headers=HEADERS)
    assert response.status_code == 403, response.text
    assert "symlink" in response.json()["detail"]


@pytest.mark.parametrize("leftover", [True, False], ids=["unfinished", "finished"])
def test_an_unfinished_unseal_is_refused_until_the_cli_finishes_it(
    tmp_path: Path, leftover: bool
) -> None:
    """The server must not redact over digests that still describe the sealed bytes."""
    cap = _capsule(tmp_path, sealed=False)
    kept = ".seal.unsealed-20261218T050000Z"
    (cap / kept).mkdir()
    event = {
        "unsealed_at": "2026-12-18T05:00:00Z",
        "unsealed_by": "alice",
        "reason": "leaked key",
        "command": "nova redact",
        "seal_moved_to": kept,
        "seal_verified_before_removal": True,
    }
    (cap / "unseal-record.json").write_text(json.dumps({"events": [event]}))
    if leftover:
        (cap / "capsule.yaml").write_text(
            "run_id: run-1\nevidence_digests:\n  trace.jsonl:\n    sha256: x\n"
        )
    before = _snapshot(cap)

    response = _post(tmp_path, cap)

    if not leftover:  # nothing left to finish: a capsule sealed without digests
        assert response.status_code == 200, response.text
        return
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == (
        "an earlier unseal did not finish; run `nova redact` on this capsule to finish it"
    )
    assert _snapshot(cap) == before
