"""``POST /api/runs/{run_id}/verify`` reads a removed seal as tampering.

The CLI already does (``nova verify``): a capsule whose ``.seal/`` is gone, with no unseal
record explaining it, but whose run the configured NovaSeal log holds, was sealed and is
no longer. The route answers the same, and never says where the log or capsule lives.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
RUN = "run-1"


class _FakeLog:
    """A stand-in for the configured Merkle log: it holds the given run ids."""

    def __init__(self, runs: list[str]) -> None:
        self._runs = runs

    def run_entries(self, run_id: str) -> list[dict[str, Any]]:
        return [{"run_id": r} for r in self._runs if r == run_id]

    def close(self) -> None:
        pass


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Point the server's log lookup at a fake log that holds RUN, and return a setter."""
    from novafabric.trust.novaseal import config as seal_config
    from novafabric.trust.novaseal import merkle

    state: dict[str, Any] = {"runs": [RUN], "error": None}

    def _open(location: object, *, read_only: bool = False) -> _FakeLog:
        if state["error"] is not None:
            raise state["error"]
        return _FakeLog(state["runs"])

    place = tmp_path / "merkle.db"
    place.touch()  # nothing is opened at a place where there is nothing
    monkeypatch.setattr(seal_config, "resolve_merkle_db_uri", lambda *a, **k: str(place))
    monkeypatch.setattr(merkle, "open_existing_merkle_log", _open)
    return state


def _capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "runs" / RUN
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(json.dumps({"run_id": RUN}))
    (cap / "trace.jsonl").write_text("one\n")
    return cap


def _verify(tmp_path: Path, cap: Path) -> Any:
    app = create_app(
        token=TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as client:
        return client.post(f"/api/runs/{RUN}/verify", headers=HEADERS)


def test_a_removed_seal_of_a_logged_run_reads_as_tampering(tmp_path: Path, log: Any) -> None:
    cap = _capsule(tmp_path)  # .seal/ is gone; no unseal record

    response = _verify(tmp_path, cap)

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["sealed"] is False
    assert data["tampered"] is True
    assert data["seal_logged_and_gone"] is True
    assert "tampering" in data["message"] and RUN in data["message"]
    assert data["not_covered_by_seal"] is None
    assert str(tmp_path) not in response.text  # no server path in the answer


@pytest.mark.parametrize("record", ["not json", '{"events": []}'])
def test_an_unusable_unseal_record_does_not_hide_a_removed_seal(
    tmp_path: Path, log: Any, record: str
) -> None:
    cap = _capsule(tmp_path)
    (cap / "unseal-record.json").write_text(record)

    response = _verify(tmp_path, cap)

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["sealed"] is False
    assert data["tampered"] is True
    assert data["unseal_record_unusable"] is True
    assert "seal_logged_and_gone" not in data  # the damaged record is what the screens report
    assert "unseal-record.json cannot be used" in data["message"]
    assert "tampering" in data["message"] and RUN in data["message"]
    assert str(tmp_path) not in response.text


def test_a_finding_that_cannot_tell_claims_no_logged_seal(
    tmp_path: Path, log: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.trust.novaseal import manifest_digest
    from novafabric.trust.novaseal.removed_seal import CANNOT_TELL_SEALED

    monkeypatch.setattr(manifest_digest, "removed_seal_detail", lambda _: CANNOT_TELL_SEALED)

    data = _verify(tmp_path, _capsule(tmp_path)).json()

    assert data["tampered"] is True
    assert "seal_logged_and_gone" not in data


def test_a_run_the_log_does_not_hold_keeps_the_old_answer(tmp_path: Path, log: Any) -> None:
    log["runs"] = ["run-other"]
    cap = _capsule(tmp_path)

    data = _verify(tmp_path, cap).json()

    assert data["sealed"] is False
    assert "tampered" not in data
    assert "was not sealed with NovaSeal" in data["message"]


def test_with_no_log_the_old_answer_stands(tmp_path: Path, log: Any) -> None:
    log["error"] = FileNotFoundError("no log")
    cap = _capsule(tmp_path)

    data = _verify(tmp_path, cap).json()

    assert "tampered" not in data
    assert data["sealed"] is False


def test_a_recorded_removal_is_still_unsealed_not_tampering(tmp_path: Path, log: Any) -> None:
    cap = _capsule(tmp_path)
    event = {
        "unsealed_at": "2026-12-18T05:00:00Z",
        "unsealed_by": "alice",
        "reason": "leaked key",
        "command": "nova redact",
        "seal_moved_to": ".seal.unsealed-20261218T050000Z",
        "seal_verified_before_removal": True,
    }
    (cap / "unseal-record.json").write_text(json.dumps({"events": [event]}))

    data = _verify(tmp_path, cap).json()

    assert data["unsealed"] is True
    assert "tampered" not in data
    assert "removed on purpose" in data["message"]


def test_a_log_in_postgres_is_said_to_be_not_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.trust.novaseal.removed_seal import LOG_NOT_CHECKED

    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", "postgresql://db.invalid/seals")

    answer = _verify(tmp_path, _capsule(tmp_path)).json()

    assert answer["sealed"] is False
    assert "tampered" not in answer
    assert LOG_NOT_CHECKED in answer["message"]
