"""Every ``nova serve`` route that turns a path parameter into a name takes exactly one safe segment.

``.``, NUL and a backslash (sent percent-encoded) are refused with 400 on each
route, the same rule as ``DELETE /api/runs/{run_id}`` and ``/v0/capsules``
(:func:`novafabric._safe_path.is_safe_path_segment`), and a legitimate id still
reaches the handler.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import reports  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-single-segment-ids"
H = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
BAD = ["%2E", "%2e", "%00", "a%5Cb"]


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    keep = base / "keep-me"
    keep.mkdir(parents=True)
    (keep / "capsule.yaml").write_text(
        yaml.safe_dump({"schema_version": "1.0.0", "run_id": "keep-me", "status": "success"})
    )
    return base


@pytest.fixture
def client(capsule_dir: Path, tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
        capsule_dir=capsule_dir,
        token=TOKEN,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app) as c:
        yield c


def _call(client: TestClient, method: str, url: str) -> int:
    return client.request(method, url, headers=H).status_code


ROUTES = [
    ("GET", "/api/runs/{id}"),
    ("GET", "/api/runs/{id}/tree"),
    ("GET", "/api/runs/{id}/run-lineage"),
    ("DELETE", "/api/runs/{id}"),
    ("DELETE", "/api/admin/tokens/{id}"),
    ("GET", "/api/assets/{id}/diff?from_version=1.0.0&to_version=2.0.0"),
    ("GET", "/api/assets/agent/diff?from_version={id}&to_version=2.0.0"),
    ("GET", "/api/assets/agent/diff?from_version=1.0.0&to_version={id}"),
]


@pytest.mark.parametrize(("method", "template"), ROUTES)
@pytest.mark.parametrize("bad", BAD)
def test_route_refuses_an_id_that_is_not_one_segment(
    client: TestClient, capsule_dir: Path, method: str, template: str, bad: str
) -> None:
    r = client.request(method, template.format(id=bad), headers=H)
    if template.startswith("/api/assets/{id}/") and bad.lower() == "%2e":
        # No route matches a dot segment in an asset name, so that none redirects to one.
        assert r.status_code == 404, r.text
    else:
        assert r.status_code == 400, r.text
        assert r.json()["detail"].startswith("invalid ")
    assert (capsule_dir / "keep-me" / "capsule.yaml").is_file()


def test_legitimate_ids_still_reach_the_handlers(client: TestClient) -> None:
    assert _call(client, "GET", "/api/runs/keep-me") == 200
    assert _call(client, "GET", "/api/runs/no-such-run") == 404
    assert _call(client, "GET", "/api/runs/keep-me/run-lineage") == 200
    assert _call(client, "GET", "/api/runs/keep-me/tree") != 400
    assert _call(client, "DELETE", "/api/admin/tokens/deadbeefdeadbeef") == 404
    diff = "/api/assets/no-such-asset/diff?from_version=1.0.0&to_version=2.0.0"
    assert _call(client, "GET", diff) == 404


def _write_manifest(directory: Path, run_id: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"schema_version": "1.0.0", "run_id": run_id, "status": "success"})
    )


def test_compliance_posture_report_answers_for_a_real_run(capsule_dir: Path) -> None:
    """The positive control: the decoys below would produce rows if they were reached."""
    cols, rows = reports.report_compliance_posture(capsule_dir, "keep-me")
    assert cols == reports.COMPLIANCE_POSTURE_COLS
    assert rows


@pytest.mark.parametrize("bad", [".", "..", "", "a\\b", "x\x00y", "a/b"])
def test_compliance_posture_report_returns_no_rows_for_a_non_segment_run_id(
    capsule_dir: Path, bad: str
) -> None:
    # Decoys: a manifest at the root of the capsule dir (what ``capsule_dir / "."``
    # names) and a capsule whose manifest carries the bad value as its run_id.
    _write_manifest(capsule_dir, bad)
    _write_manifest(capsule_dir / "decoy", bad)
    cols, rows = reports.report_compliance_posture(capsule_dir, bad)
    assert cols == reports.COMPLIANCE_POSTURE_COLS
    assert rows == []


EXPORT = "/api/compliance/export/public-incident"


@pytest.mark.parametrize("bad", [".", "..", "a\\b", "x\x00y", "\x07"])
def test_compliance_export_refuses_a_non_segment_run_id(
    client: TestClient, capsule_dir: Path, bad: str
) -> None:
    _write_manifest(capsule_dir / "decoy", bad)
    r = client.post(EXPORT, json={"run_id": bad, "incident_ref": "inc-7"}, headers=H)
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "invalid run_id"


def test_compliance_export_still_resolves_a_real_run(client: TestClient) -> None:
    r = client.post(EXPORT, json={"run_id": "keep-me", "incident_ref": "inc-7"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["run_id"] == "keep-me"


@pytest.mark.parametrize("bad", [".", "..", "a\\b", "x\x00y", "\x07"])
def test_bare_capsule_path_must_be_one_segment(client: TestClient, bad: str) -> None:
    """``capsule_path`` without a ``/`` is a run id: one safe segment, or 400."""
    r = client.post("/api/lineage/import", json={"capsule_path": bad}, headers=H)
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "invalid capsule_path"
    r = client.request(
        "GET", "/api/assure/keep-me", params={"capsule_path": bad}, headers=H
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "invalid capsule_path"


def test_bare_capsule_path_still_names_a_capsule(client: TestClient) -> None:
    r = client.post("/api/lineage/import", json={"capsule_path": "keep-me"}, headers=H)
    assert r.status_code == 200, r.text
    r = client.request(
        "GET", "/api/assure/keep-me", params={"capsule_path": "keep-me"}, headers=H
    )
    assert r.status_code == 200, r.text
    assert r.json().get("reason") != "Capsule not found for run_id=keep-me"
