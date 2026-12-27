"""A credential that could not be issued leaves nothing live behind.

The failures are real ones of the storage, not replaced functions: a token database that
cannot be opened, and a database that refuses one kind of write.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from novafabric.server import api_keys, workspace_store  # noqa: E402

from .test_server_audit_actor import _chained, _server  # noqa: E402
from .test_server_write_audit import Server  # noqa: E402

ADMIN = "admin@example.test"


def _sql(server: Server, statement: str) -> None:
    with closing(sqlite3.connect(server.db)) as conn, conn:
        conn.execute(statement)


def _refuse(server: Server, name: str, write: str) -> None:
    """Make the registry database refuse *write*, for example ``DELETE ON api_keys``."""
    _sql(server, f"CREATE TRIGGER {name} BEFORE {write} BEGIN SELECT RAISE(ABORT, 'no'); END")


def _token_database(server: Server) -> Path:
    return server.root / "offline-tokens.db"  # beside offline.key


def _accounts(server: Server) -> list[tuple[str, int]]:
    rows = workspace_store.list_service_accounts(db_path=server.db)
    return [(row["name"], row["disabled"]) for row in rows]


@pytest.mark.parametrize("step", ["the token is not issued", "its id is not stored"])
def test_an_account_whose_token_could_not_be_issued_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    assert _accounts(server) == []  # makes the tables
    if step == "the token is not issued":
        _token_database(server).mkdir()
    else:
        _refuse(server, "no_token_id", "UPDATE ON service_accounts")

    refused = server.client.post("/v0/service-accounts", json={"name": "ci"})

    assert refused.status_code >= 500, refused.text
    assert _accounts(server) == []
    (entry,) = _chained(server)
    assert entry.event_type.value == "service_account.disable"
    assert entry.actor == ADMIN
    assert entry.resource_id
    assert entry.details["subject"] == "svc:ci"
    assert entry.details["withdrawn"] is True
    assert entry.details["error"]
    assert (entry.details["token_id"] is None) == (step == "the token is not issued")
    record = server.one("create_service_account")
    assert (record["result"], record["actor_token_fp"]) == ("error", ADMIN)

    # The name is free again.
    if step == "the token is not issued":
        _token_database(server).rmdir()
    else:
        _sql(server, "DROP TRIGGER no_token_id")
    assert server.client.post("/v0/service-accounts", json={"name": "ci"}).status_code == 201


def test_an_account_that_cannot_be_removed_is_recorded_as_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    assert _accounts(server) == []
    _token_database(server).mkdir()
    _refuse(server, "no_delete", "DELETE ON service_accounts")

    refused = server.client.post("/v0/service-accounts", json={"name": "ci"})

    assert refused.status_code >= 500, refused.text
    assert _accounts(server) == [("ci", 0)]
    (entry,) = _chained(server)
    assert entry.event_type.value == "service_account.create"
    assert entry.details["token_id"] is None
    assert entry.details["error"]
    assert server.one("create_service_account")["result"] == "error"


def test_a_rotation_that_fails_leaves_no_successor_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    made = server.client.post("/v0/api-keys", json={"owner": "ci"}).json()
    key_id = made["api_key"]["key_id"]
    before = len(_chained(server))
    _refuse(server, "no_claim", "UPDATE OF rotated_to ON api_keys")

    refused = server.client.post(f"/v0/api-keys/{key_id}/rotate")

    assert refused.status_code >= 500, refused.text
    assert [row["key_id"] for row in api_keys.list_keys(db_path=server.db)] == [key_id]
    assert api_keys.verify_key(made["key"], db_path=server.db) is not None
    assert len(_chained(server)) == before  # nothing changed

    _sql(server, "DROP TRIGGER no_claim")
    assert server.client.post(f"/v0/api-keys/{key_id}/rotate").status_code == 201
