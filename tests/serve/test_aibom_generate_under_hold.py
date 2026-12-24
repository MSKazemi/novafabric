"""``POST /api/aibom/generate`` replaces no ``aibom.json`` of a held capsule; it may add one."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "capsules" / "minimal-run"
OLD = b'{"recorded": "earlier"}\n'


@pytest.fixture
def cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    capsule = tmp_path / "runs" / "run-1"
    shutil.copytree(EXAMPLE, capsule)
    (capsule / "aibom.json").write_bytes(OLD)
    return capsule


def _post(tmp_path: Path, cap: Path, body: dict[str, Any]):  # type: ignore[no-untyped-def]
    app = create_app(
        token=TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        return client.post("/api/aibom/generate", headers=HEADERS, json=body)


def _hold() -> str:
    from novafabric.retention.holds import place_hold

    return place_hold("other", "case 1", actor="t").hold_id


def test_a_hold_answers_409_and_the_file_stays(tmp_path: Path, cap: Path) -> None:
    hold_id = _hold()
    response = _post(tmp_path, cap, {"run_id": "run-1", "force": True})
    assert response.status_code == 409, response.text
    assert hold_id in response.json()["detail"]
    assert str(tmp_path) not in response.text
    assert (cap / "aibom.json").read_bytes() == OLD


def test_a_batch_counts_the_held_one_and_adds_the_missing(tmp_path: Path, cap: Path) -> None:
    other = cap.parent / "run-2"
    shutil.copytree(EXAMPLE, other)
    _hold()
    answer = _post(tmp_path, cap, {"all": True, "force": True}).json()
    assert (answer["ok"], answer["written"], answer["failed"]) == (False, 1, 1), answer
    assert answer["errors"][0].startswith("run-1: ")
    assert (cap / "aibom.json").read_bytes() == OLD
    assert (other / "aibom.json").is_file()


def test_an_unreadable_worm_database_is_named_without_its_path(tmp_path: Path, cap: Path) -> None:
    registry = tmp_path / "nf" / "registries" / "r"
    registry.mkdir(parents=True)
    (registry / "worm.db").write_bytes(b"not a database, whatever its name says")
    response = _post(tmp_path, cap, {"run_id": "run-1", "force": True})
    assert response.status_code == 409, response.text
    assert "WORM database" in response.json()["detail"]
    assert str(tmp_path) not in response.text
    assert (cap / "aibom.json").read_bytes() == OLD


def test_without_a_hold_the_file_is_replaced(tmp_path: Path, cap: Path) -> None:
    response = _post(tmp_path, cap, {"run_id": "run-1", "force": True})
    assert response.status_code == 200, response.text
    assert (cap / "aibom.json").read_bytes() != OLD
