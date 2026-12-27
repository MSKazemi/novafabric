"""Every seal state ``POST /api/runs/{run_id}/verify`` answers, listed once.

``tests/fixtures/dashboard/seal-states.json`` holds, per state, the flags the route sends and
the words each console screen shows for them. This module checks the flags against the route;
``ui/dashboard/tests/unit/seal-states-table.test.tsx`` checks the words.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.trust.novaseal import config as seal_config  # noqa: E402
from novafabric.trust.novaseal import manifest_digest, merkle  # noqa: E402
from novafabric.trust.novaseal.removed_seal import CANNOT_TELL_SEALED  # noqa: E402
from serve.test_run_verify_per_check_fields import RUN_ID, _capsule  # noqa: E402

TOKEN = "test-token-seal-states-table"
TABLE = {
    row["state"]: row["flags"]
    for row in json.loads(
        (Path(__file__).parent.parent / "fixtures" / "dashboard" / "seal-states.json").read_text()
    )
}
#: The keys that tell one state from another; a state's answer holds exactly its flags.
FLAGS = {
    "sealed",
    "valid",
    "unsealed",
    "inconsistent",
    "tampered",
    "seal_logged_and_gone",
    "unseal_record_unusable",
    "sealed_manifest_digest_status",
}
#: Fields of an answer without a seal that carry words or facts, not a state.
PLAIN = {
    "configured",
    "message",
    "not_covered_by_seal",
    "sealed_manifest_digest",
    "unseal",
    "kept_seals",
}
#: ``return`` statements of the route that answer ``"sealed": False``.
ANSWERS_WITHOUT_A_SEAL = 5


class _Log:
    def __init__(self, runs: list[str]) -> None:
        self._runs = runs

    def run_entries(self, run_id: str) -> list[dict[str, Any]]:
        return [{"run_id": r} for r in self._runs if r == run_id]

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(name, raising=False)


def _log_holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *runs: str) -> None:
    place = tmp_path / "merkle.db"
    place.touch()  # nothing is opened at a place where there is nothing
    monkeypatch.setattr(seal_config, "resolve_merkle_db_uri", lambda *a, **k: str(place))
    monkeypatch.setattr(merkle, "open_existing_merkle_log", lambda *a, **k: _Log(list(runs)))


def _unsealed(tmp_path: Path) -> Path:
    capsule = tmp_path / "runs" / RUN_ID
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(json.dumps({"run_id": RUN_ID}))
    return capsule


def _build(state: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if state.startswith("sealed-"):
        capsule = _capsule(tmp_path)
        if state == "sealed-failed":
            (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")
        if state == "sealed-not-checkable":
            config = tmp_path / "novaseal.yaml"
            config.write_text("merkle_db: *nothing\n")
            monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))
        return
    capsule = _unsealed(tmp_path)
    finding = state in ("logged-and-gone", "record-unusable-and-finding")
    if state == "removal-not-checked":
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", "postgresql://db.invalid/seals")
    else:
        _log_holds(tmp_path, monkeypatch, RUN_ID if finding else "another-run")
    if state == "cannot-tell":
        monkeypatch.setattr(manifest_digest, "removed_seal_detail", lambda _: CANNOT_TELL_SEALED)
    elif state == "removed-on-purpose":
        event = {
            "unsealed_at": "2026-12-18T05:00:00Z",
            "unsealed_by": "alice",
            "reason": "leaked key",
            "command": "nova redact",
            "seal_moved_to": ".seal.unsealed-20261218T050000Z",
            "seal_verified_before_removal": True,
        }
        (capsule / "unseal-record.json").write_text(json.dumps({"events": [event]}))
    elif state == "kept-seal-unexplained":
        (capsule / ".seal.unsealed-20261218T050000Z").mkdir()
    elif state.startswith("record-unusable"):
        (capsule / "unseal-record.json").write_text("not json")


def _route(tmp_path: Path) -> Any:
    app = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    with TestClient(app) as client:
        response = client.post(
            f"/api/runs/{RUN_ID}/verify",
            headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("state", list(TABLE))
def test_the_route_answers_each_state_with_the_flags_of_the_table(
    state: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build(state, tmp_path, monkeypatch)

    answer = _route(tmp_path)

    assert {key: answer[key] for key in FLAGS & set(answer)} == TABLE[state]
    if not answer["sealed"]:
        assert set(answer) - FLAGS - PLAIN == set(), "a new field: is it a new state?"


def test_a_new_answer_without_a_seal_must_join_the_table(tmp_path: Path) -> None:
    app = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    route = next(r for r in app.routes if getattr(r, "path", "") == "/api/runs/{run_id}/verify")

    source = inspect.getsource(route.endpoint)  # type: ignore[attr-defined]

    assert source.count('"sealed": False') == ANSWERS_WITHOUT_A_SEAL
