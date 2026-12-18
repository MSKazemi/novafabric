"""``GET /v0/replays/{id}/events`` re-checks its credential while it is open.

The rule is the one ``nova serve`` streams follow: every
``NOVA_SERVE_STREAM_RECHECK_SECONDS`` (default 15, at most 30), and at once when
this server changes who may do what.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from httpx import Response  # noqa: E402

from novafabric.server import api_keys, rbac_store, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ScimConfig, ServerConfig  # noqa: E402
from novafabric.server.offline_tokens import generate_keypair, issue_token  # noqa: E402
from novafabric.server.routes import replays  # noqa: E402

LOCAL = "local-admin-token-for-tests-0123456789"
ADMIN = {"Authorization": f"Bearer {LOCAL}"}
INTERVAL = "NOVA_SERVE_STREAM_RECHECK_SECONDS"
SCIM = {"Authorization": "Bearer scim-token-for-tests-0123456789"}


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recheck: str) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.setenv(INTERVAL, recheck)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    pem = tmp_path / "keys" / "offline-key.pem"
    generate_keypair(pem)
    config = ServerConfig(
        local_token=LOCAL,
        db_path=str(tmp_path / "registry.db"),
        offline_key_path=str(pem),
        scim=ScimConfig(enabled=True),
    )
    config.scim_token = SCIM["Authorization"].removeprefix("Bearer ")
    return TestClient(create_app(config))


@pytest.fixture()
def fast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Short interval: the periodic re-check is what ends a stream."""
    with _client(tmp_path, monkeypatch, "0.1") as client:
        yield client


@pytest.fixture()
def slow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Longest interval: only the revocation event can end a stream early."""
    with _client(tmp_path, monkeypatch, "30") as client:
        yield client


def _running_replay(replay_id: str) -> None:
    """A replay that stays ``running`` until the test says otherwise."""
    store = replays._jobs()
    store.enqueue("replay", {"run_id": "run-1", "mode": "dry_run"}, job_id=replay_id)
    assert store.claim_job(replay_id, "test-worker", lease_seconds=60) is not None
    replays._push_event(replay_id, "progress", {"message": "before"})


def _reader_key(tmp_path: Path) -> tuple[str, str]:
    key, record = api_keys.create_key(
        "viewer@example.com", ["reader"], actor="test", db_path=tmp_path / "registry.db"
    )
    return key, record["key_id"]


def _read_events(
    client: TestClient, replay_id: str, key: str, during: Callable[[], None]
) -> tuple[str, float]:
    """Read the whole stream while *during* runs beside it; (body, seconds open)."""
    failures: list[BaseException] = []

    def beside() -> None:
        try:
            time.sleep(0.5)  # the stream is open and has sent what it had
            during()
            time.sleep(1.0)
            replays._push_event(replay_id, "progress", {"message": "after"})
            time.sleep(0.5)
            replays._jobs().cancel(replay_id)  # ends a stream that is still open
        except BaseException as exc:  # noqa: BLE001 — surfaced by the assert below
            failures.append(exc)

    thread = threading.Thread(target=beside)
    started = time.monotonic()
    thread.start()
    response = client.get(
        f"/v0/replays/{replay_id}/events", headers={"Authorization": f"Bearer {key}"}
    )
    elapsed = time.monotonic() - started
    thread.join(timeout=10)
    assert not failures, failures
    assert response.status_code == 200, response.text
    return response.text, elapsed


def test_key_revoked_elsewhere_ends_the_stream(fast: TestClient, tmp_path: Path) -> None:
    _running_replay("r-revoked")
    key, key_id = _reader_key(tmp_path)

    body, _ = _read_events(
        fast,
        "r-revoked",
        key,
        lambda: api_keys.revoke_key(key_id, actor="test", db_path=tmp_path / "registry.db"),
    )

    assert "before" in body
    assert "after" not in body
    assert "cancelled" not in body


def test_revocation_through_the_api_ends_the_stream_at_once(
    slow: TestClient, tmp_path: Path
) -> None:
    _running_replay("r-api")
    key, key_id = _reader_key(tmp_path)

    def revoke() -> None:
        assert slow.delete(f"/v0/api-keys/{key_id}", headers=ADMIN).status_code == 200

    body, _ = _read_events(slow, "r-api", key, revoke)

    assert "before" in body
    assert "after" not in body


def test_a_write_on_another_admin_route_also_re_checks_at_once(
    slow: TestClient, tmp_path: Path
) -> None:
    _running_replay("r-other")
    key, key_id = _reader_key(tmp_path)

    def revoke() -> None:
        api_keys.revoke_key(key_id, actor="test", db_path=tmp_path / "registry.db")
        done = slow.post("/v0/admin/offline-tokens/some-token-id/revoke", headers=ADMIN)
        assert done.status_code == 200, done.text

    body, _ = _read_events(slow, "r-other", key, revoke)

    assert "after" not in body


def test_a_check_that_cannot_be_made_ends_the_stream(
    fast: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _running_replay("r-broken")
    key, _ = _reader_key(tmp_path)

    def unreadable(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    body, _ = _read_events(
        fast, "r-broken", key, lambda: monkeypatch.setattr(api_keys, "verify_key", unreadable)
    )

    assert "before" in body
    assert "after" not in body


def test_an_active_key_keeps_receiving_until_the_replay_ends(
    fast: TestClient, tmp_path: Path
) -> None:
    _running_replay("r-active")
    key, _ = _reader_key(tmp_path)

    body, elapsed = _read_events(fast, "r-active", key, lambda: None)

    assert "before" in body
    assert "after" in body
    assert "cancelled" in body
    assert elapsed >= 1.5


# ---------------------------------------------------------------------------
# Authority that comes from bindings: roles, memberships, accounts, SCIM
# ---------------------------------------------------------------------------


def _db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


def _ok(response: Response) -> None:
    assert response.status_code in (200, 201, 204), response.text


def _tenant(client: TestClient, slug: str, principal: str) -> tuple[str, str]:
    """An org and a workspace in it, with *principal* a reader there."""
    org = client.post("/v0/orgs", json={"slug": slug, "name": slug}, headers=ADMIN)
    _ok(org)
    org_id = org.json()["org"]["id"]
    workspace = client.post(
        "/v0/workspaces",
        json={"org_id": org_id, "slug": f"{slug}-ws", "name": slug},
        headers=ADMIN,
    )
    _ok(workspace)
    ws_id = workspace.json()["workspace"]["id"]
    _ok(
        client.post(
            f"/v0/workspaces/{ws_id}/memberships",
            json={"principal": principal, "role": "reader"},
            headers=ADMIN,
        )
    )
    return org_id, ws_id


def _roleless_token(tmp_path: Path, subject: str) -> str:
    """A token with no roles of its own: what it may do comes from bindings."""
    return issue_token(subject, [], 1, tmp_path / "keys" / "offline-key.pem")


def _assert_ended(body: str) -> None:
    assert "before" in body
    assert "after" not in body
    assert "cancelled" not in body


def test_losing_a_global_role_ends_the_stream(slow: TestClient, tmp_path: Path) -> None:
    _tenant(slow, "other", "someone-else@example.com")  # bindings are in use
    rbac_store.assign_role("carol@example.com", "reader", "test", db_path=_db(tmp_path))
    token = _roleless_token(tmp_path, "carol@example.com")
    _running_replay("r-role")

    body, _ = _read_events(
        slow,
        "r-role",
        token,
        lambda: _ok(
            slow.delete("/v0/admin/roles/carol@example.com/reader", headers=ADMIN)
        ),
    )

    _assert_ended(body)


def test_losing_a_workspace_membership_ends_the_stream(
    slow: TestClient, tmp_path: Path
) -> None:
    _, ws_id = _tenant(slow, "acme", "carol@example.com")
    token = _roleless_token(tmp_path, "carol@example.com")
    _running_replay("r-ws")

    body, _ = _read_events(
        slow,
        "r-ws",
        token,
        lambda: _ok(
            slow.delete(
                f"/v0/workspaces/{ws_id}/memberships/carol@example.com/reader",
                headers=ADMIN,
            )
        ),
    )

    _assert_ended(body)


def test_losing_an_org_membership_ends_the_stream(
    fast: TestClient, tmp_path: Path
) -> None:
    """Org bindings have no REST route, so the interval is what notices."""
    org_id, _ = _tenant(fast, "acme", "someone-else@example.com")
    workspace_store.add_membership(
        "carol@example.com", "org", org_id, "reader", "test", db_path=_db(tmp_path)
    )
    token = _roleless_token(tmp_path, "carol@example.com")
    _running_replay("r-org")

    body, _ = _read_events(
        fast,
        "r-org",
        token,
        lambda: workspace_store.remove_membership(
            "carol@example.com", "org", org_id, "reader", db_path=_db(tmp_path)
        ),
    )

    _assert_ended(body)


def test_disabling_a_service_account_ends_the_stream(slow: TestClient) -> None:
    _, ws_id = _tenant(slow, "acme", "svc:ci")
    created = slow.post(
        "/v0/service-accounts", json={"name": "ci", "expires_in_days": 1}, headers=ADMIN
    )
    _ok(created)
    account_id = created.json()["service_account"]["id"]
    _running_replay("r-svc")

    body, _ = _read_events(
        slow,
        "r-svc",
        created.json()["token"],
        lambda: _ok(
            slow.post(f"/v0/service-accounts/{account_id}/disable", headers=ADMIN)
        ),
    )

    _assert_ended(body)


_DEACTIVATE = {
    "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
    "Operations": [{"op": "replace", "path": "active", "value": False}],
}


@pytest.mark.parametrize("operation", ["deactivate", "delete"])
def test_scim_deprovisioning_ends_the_stream(
    slow: TestClient, tmp_path: Path, operation: str
) -> None:
    user = slow.post(
        "/scim/v2/Users",
        json={
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
            "userName": "viewer@example.com",
            "active": True,
        },
        headers=SCIM,
    )
    _ok(user)
    url = f"/scim/v2/Users/{user.json()['id']}"
    key, _ = _reader_key(tmp_path)  # owned by viewer@example.com
    replay_id = f"r-scim-{operation}"  # event buffers outlive a test: one id each
    _running_replay(replay_id)

    def deprovision() -> None:
        if operation == "delete":
            _ok(slow.delete(url, headers=SCIM))
        else:
            _ok(slow.patch(url, json=_DEACTIVATE, headers=SCIM))

    body, _ = _read_events(slow, replay_id, key, deprovision)

    _assert_ended(body)


def test_one_tenants_change_does_not_end_anothers_stream(
    slow: TestClient, tmp_path: Path
) -> None:
    _, ws_a = _tenant(slow, "tenant-a", "carol@example.com")
    _tenant(slow, "tenant-b", "dave@example.com")
    bodies: dict[str, str] = {}

    def watch(name: str, subject: str) -> threading.Thread:
        _running_replay(name)
        token = _roleless_token(tmp_path, subject)

        def read() -> None:
            response = slow.get(
                f"/v0/replays/{name}/events",
                headers={"Authorization": f"Bearer {token}"},
            )
            bodies[name] = response.text

        thread = threading.Thread(target=read)
        thread.start()
        return thread

    streams = [watch("r-a", "carol@example.com"), watch("r-b", "dave@example.com")]
    time.sleep(0.5)
    _ok(
        slow.delete(
            f"/v0/workspaces/{ws_a}/memberships/carol@example.com/reader", headers=ADMIN
        )
    )
    time.sleep(1.0)
    for name in ("r-a", "r-b"):
        replays._push_event(name, "progress", {"message": "after"})
    time.sleep(0.5)
    for name in ("r-a", "r-b"):
        replays._jobs().cancel(name)
    for thread in streams:
        thread.join(timeout=20)

    _assert_ended(bodies["r-a"])
    assert "after" in bodies["r-b"]
    assert "cancelled" in bodies["r-b"]
