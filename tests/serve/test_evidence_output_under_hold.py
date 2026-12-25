"""``POST /api/evidence/{run_id}`` replaces no file of a held capsule; it may add one."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "capsules" / "minimal-run"
OLD = b"recorded earlier"


@pytest.fixture
def cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A capsule in the exports folder, where a request may write."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    shutil.copytree(EXAMPLE, tmp_path / "runs" / "run-1")
    capsule = tmp_path / "nf" / "exports" / "run-9"
    shutil.copytree(EXAMPLE, capsule)
    (capsule / "old.zip").write_bytes(OLD)
    return capsule


def _post(tmp_path: Path, output: Path):  # type: ignore[no-untyped-def]
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app) as client:
        body = {"output_path": str(output), "confirmed": True}
        return client.post("/api/evidence/run-1", headers=HEADERS, json=body)


def _hold() -> str:
    from novafabric.retention.holds import place_hold

    return place_hold("other", "case 1", actor="t").hold_id


def test_a_hold_answers_409_and_the_file_stays(tmp_path: Path, cap: Path) -> None:
    hold_id = _hold()
    response = _post(tmp_path, cap / "old.zip")
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert hold_id in detail and "old.zip" in detail
    assert str(tmp_path) not in response.text
    assert (cap / "old.zip").read_bytes() == OLD


def test_an_unreadable_worm_database_is_named_without_its_path(tmp_path: Path, cap: Path) -> None:
    registry = tmp_path / "nf" / "registries" / "r"
    registry.mkdir(parents=True)
    (registry / "worm.db").write_bytes(b"not a database, whatever its name says")
    response = _post(tmp_path, cap / "old.zip")
    assert response.status_code == 409, response.text
    assert "WORM database" in response.json()["detail"]
    assert str(tmp_path) not in response.text
    assert (cap / "old.zip").read_bytes() == OLD


def test_a_new_file_and_a_file_outside_a_capsule_are_written_under_a_hold(
    tmp_path: Path, cap: Path
) -> None:
    outside = cap.parent / "out.zip"
    outside.write_bytes(OLD)
    _hold()
    for target in (cap / "new.zip", outside):
        response = _post(tmp_path, target)
        assert response.status_code == 200, response.text
        assert target.read_bytes()[:2] == b"PK"


def test_without_a_hold_the_file_is_replaced(tmp_path: Path, cap: Path) -> None:
    response = _post(tmp_path, cap / "old.zip")
    assert response.status_code == 200, response.text
    assert (cap / "old.zip").read_bytes() != OLD
