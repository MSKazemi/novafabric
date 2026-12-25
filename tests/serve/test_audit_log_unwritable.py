"""A dashboard audit log that cannot be written stops an action before it starts.

One that fails only afterwards leaves the action's own answer, marked as not recorded,
so the caller does not repeat what was done.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capsule_migration._converter import CapsuleMigrator  # noqa: E402
from novafabric.serve import audit  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "unwritable-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
UNWRITABLE = "the dashboard audit log cannot be written, so nothing was done"
SENT = "Zebra-Sentence-Sent-By-The-Caller"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    (tmp_path / "home" / SENT).mkdir(parents=True)
    (tmp_path / "runs").mkdir()
    return tmp_path


@pytest.fixture()
def migrations(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The calls of the action behind ``/api/capsule-migrate``."""
    ran: list[Any] = []

    def migrate(self: Any, source: Path, output: Path) -> Any:
        ran.append(source)
        return SimpleNamespace(files_updated=[], lineage_edge_id=None, warning=None)

    monkeypatch.setattr(CapsuleMigrator, "migrate", migrate)
    return ran


def _migrate(home: Path, source: str = SENT) -> Any:
    client = TestClient(
        create_app(
            token=TOKEN, capsule_dir=home / "runs", db_path=home / "r.db", static_dir=None
        ),
        raise_server_exceptions=False,
    )
    return client.post(
        "/api/capsule-migrate", headers=HEADERS, json={"source": source, "output": "out"}
    )


def _full(monkeypatch: pytest.MonkeyPatch) -> None:
    def append(**kwargs: Any) -> Any:
        raise OSError(f"no space left for {SENT}")

    monkeypatch.setattr(audit, "append", append)


def test_a_log_that_cannot_be_opened_stops_the_action(
    home: Path, migrations: list[Any]
) -> None:
    (home / "audit.jsonl").mkdir()  # a directory takes no record

    answer = _migrate(home)

    assert (answer.status_code, answer.json()["detail"]) == (503, UNWRITABLE), answer.text
    assert migrations == []


def test_an_action_whose_record_fails_answers_as_it_is_and_runs_once(
    home: Path, migrations: list[Any], monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _full(monkeypatch)

    with caplog.at_level(logging.ERROR):
        answer = _migrate(home)

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["ok"], body["audit_recorded"]) == (True, False), body
    assert len(migrations) == 1
    assert "capsule_migrate" in caplog.text and SENT not in caplog.text


def test_a_refusal_whose_record_fails_keeps_its_status(
    home: Path, migrations: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _full(monkeypatch)

    answer = _migrate(home, source="gone")

    assert answer.status_code == 404, answer.text
    assert migrations == []


def test_a_recorded_action_says_nothing_about_the_record(
    home: Path, migrations: list[Any]
) -> None:
    body = _migrate(home).json()

    assert body["ok"] and "audit_recorded" not in body, body
    assert len(migrations) == 1


def test_an_unconfirmed_request_is_refused_for_what_it_lacks(home: Path) -> None:
    (home / "audit.jsonl").mkdir()
    client = TestClient(
        create_app(
            token=TOKEN, capsule_dir=home / "runs", db_path=home / "r.db", static_dir=None
        ),
        raise_server_exceptions=False,
    )
    answer = client.post(
        "/api/seal/ratchet/rotate", headers=HEADERS, json={"node_id": "node-a"}
    )
    assert answer.status_code == 400, answer.text


def _rebuild(home: Path) -> Any:
    client = TestClient(
        create_app(
            token=TOKEN, capsule_dir=home / "runs", db_path=home / "r.db", static_dir=None
        ),
        raise_server_exceptions=False,
    )
    return client.post(
        "/api/admin/rebuild-metadata-db",
        headers=HEADERS,
        json={"confirmed": True, "backend": "s3"},
    )


@pytest.fixture()
def rebuilds(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The calls of the rebuild behind the "Rebuild metadata DB" route."""
    from novafabric.object_capsule_store import backend_router, rebuild

    ran: list[Any] = []

    def run(**kwargs: Any) -> Any:
        ran.append(kwargs)
        return SimpleNamespace(
            failures=0, capsules_found=0, time_to_replay_seconds=0.0, integrity_warnings=()
        )

    monkeypatch.setattr(backend_router, "make_adapter", lambda **kwargs: object())
    monkeypatch.setattr(rebuild, "require_durable_source", lambda adapter: None)
    monkeypatch.setattr(rebuild, "rebuild_metadata_db", run)
    return ran


def test_a_rebuild_does_not_start_without_a_log(home: Path, rebuilds: list[Any]) -> None:
    (home / "audit.jsonl").mkdir()

    answer = _rebuild(home)

    assert (answer.status_code, answer.json()["detail"]) == (503, UNWRITABLE), answer.text
    assert rebuilds == []


def test_a_rebuild_whose_record_fails_answers_as_it_is(
    home: Path, rebuilds: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _full(monkeypatch)

    answer = _rebuild(home)

    assert answer.status_code == 200, answer.text
    assert (answer.json()["ok"], answer.json()["audit_recorded"]) == (True, False)
    assert len(rebuilds) == 1
