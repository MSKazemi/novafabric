"""Changes to who has access are in the hash-chained audit log of ``nova server``.

Every state-changing route is either driven here and seen to add its chain entries, or
listed with the reason it adds none. A new route fails
:func:`test_every_state_changing_route_is_chained_or_listed` until it is one of the two.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.routing import iter_route_contexts  # noqa: E402

from novafabric._route_params import plain_template  # noqa: E402
from novafabric.audit import AuditLog  # noqa: E402
from novafabric.server import rbac_store, workspace_store  # noqa: E402

from .test_server_audit_actor import CALLS, _actors, _chained, _server, _workspace  # noqa: E402
from .test_server_write_audit import SCIM, Server  # noqa: E402

ADMIN = "admin@example.test"
MEMBERS = "/v0/workspaces/{ws_id}/memberships"
HOOKS = "/v0/webhooks"

#: Each route that writes the chain, with the entries of one successful call.
CHAINED: dict[tuple[str, str], list[str]] = {
    ("POST", "/v0/admin/roles"): ["role.assign"],
    ("DELETE", "/v0/admin/roles/{subject}/{role}"): ["role.revoke"],
    ("POST", "/v0/admin/offline-tokens/{token_id}/revoke"): ["offline_token.revoke"],
    ("POST", MEMBERS): ["membership.grant"],
    ("DELETE", MEMBERS + "/{principal}/{role}"): ["membership.revoke"],
    ("POST", "/v0/service-accounts"): ["service_account.create"],
    ("POST", "/v0/service-accounts/{account_id}/disable"): ["service_account.disable"],
    ("POST", "/v0/api-keys"): ["api_key.create"],
    ("DELETE", "/v0/api-keys/{key_id}"): ["api_key.revoke"],
    ("POST", "/v0/api-keys/{key_id}/rotate"): ["api_key.create", "api_key.rotate"],
    ("POST", HOOKS): ["webhook.create"],
    ("PATCH", HOOKS + "/{hook_id}"): ["webhook.update"],
    ("DELETE", HOOKS + "/{hook_id}"): ["webhook.delete"],
    ("POST", HOOKS + "/{hook_id}/ping"): ["webhook.ping"],
    ("POST", HOOKS + "/{hook_id}/deliveries/{delivery_id}/redeliver"): ["webhook.redeliver"],
}

#: Of those, the calls that take access away: they go ahead whatever the chain says.
#: The webhook change that is driven only disables the hook.
TAKES_ACCESS_AWAY = {
    ("DELETE", "/v0/admin/roles/{subject}/{role}"),
    ("POST", "/v0/admin/offline-tokens/{token_id}/revoke"),
    ("DELETE", MEMBERS + "/{principal}/{role}"),
    ("POST", "/v0/service-accounts/{account_id}/disable"),
    ("DELETE", "/v0/api-keys/{key_id}"),
    ("PATCH", HOOKS + "/{hook_id}"),
    ("DELETE", HOOKS + "/{hook_id}"),
}

_NO_ACCESS_CHANGE = "changes no role, membership or credential"
_SCIM = "chains the role and membership changes it makes: see the SCIM tests below"

#: Every other state-changing route, with the reason it is not driven above.
NOT_CHAINED = {
    ("POST", "/v0/admin/flush-jwks"): _NO_ACCESS_CHANGE,
    ("POST", "/v0/assets"): _NO_ACCESS_CHANGE,
    ("PUT", "/v0/assets/{asset_id}/promote"): _NO_ACCESS_CHANGE,
    ("POST", "/v0/capsules"): _NO_ACCESS_CHANGE,
    ("POST", "/v0/capsules/{run_id}/scores"): _NO_ACCESS_CHANGE,
    ("DELETE", "/v0/capsules/{run_id}"): "writes its own entries (server/capsule_delete.py)",
    ("POST", "/v0/capsules/bulk-delete"): "writes its own entries (server/capsule_delete.py)",
    ("POST", "/v0/evidence"): _NO_ACCESS_CHANGE,
    ("POST", "/v0/replays"): _NO_ACCESS_CHANGE,
    ("DELETE", "/v0/replays/{replay_id}"): _NO_ACCESS_CHANGE,
    ("POST", "/v0/seal/{capsule_id}/verify"): "only verifies; it writes nothing",
    ("POST", "/v0/orgs"): "an organization by itself gives nobody a role",
    ("DELETE", "/v0/orgs/{org_id}"): "only an empty organization: it has no membership",
    ("POST", "/v0/workspaces"): "a workspace by itself gives nobody a role",
    ("DELETE", "/v0/workspaces/{ws_id}"): "only an empty workspace: it has no membership",
    ("POST", "/v0/auth/device/code"): "demo device sign-in, off by default",
    ("POST", "/v0/auth/approve"): "demo device sign-in, off by default",
    ("POST", "/v0/auth/token"): "demo device sign-in, off by default",
    ("POST", "/v0/auth/saml/acs"): "issues no session yet; records the sign-in itself",
    ("POST", "/scim/v2/Users"): _SCIM,
    ("PATCH", "/scim/v2/Users/{user_id}"): _SCIM,
    ("PUT", "/scim/v2/Users/{user_id}"): _SCIM,
    ("DELETE", "/scim/v2/Users/{user_id}"): _SCIM,
    ("POST", "/scim/v2/Groups"): _SCIM,
    ("PATCH", "/scim/v2/Groups/{group_id}"): _SCIM,
    ("PUT", "/scim/v2/Groups/{group_id}"): _SCIM,
    ("DELETE", "/scim/v2/Groups/{group_id}"): _SCIM,
}


def test_every_state_changing_route_is_chained_or_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(tmp_path, monkeypatch, demo_device_grant=True)
    found = {
        (method, plain_template(str(route.path)))
        for route in iter_route_contexts(server.app.routes)
        for method in set(route.methods or ()) - {"GET", "HEAD", "OPTIONS"}
    }
    assert not set(CHAINED) & set(NOT_CHAINED)
    assert found == set(CHAINED) | set(NOT_CHAINED)


@pytest.mark.parametrize("operation", sorted(CHAINED), ids=" ".join)
def test_a_change_adds_its_entries_to_the_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: tuple[str, str]
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    call = CALLS[operation](server)
    before = len(_chained(server))
    _actors(server, call)
    assert [e.event_type.value for e in _chained(server)[before:]] == CHAINED[operation]
    assert AuditLog(server.chain).verify() == []


@pytest.mark.parametrize("operation", sorted(CHAINED), ids=" ".join)
def test_a_chain_that_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: tuple[str, str]
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    call = CALLS[operation](server)
    server.block_chain()
    answer = call()
    if operation in TAKES_ACCESS_AWAY:
        assert answer.status_code < 300, answer.text
        assert answer.json()["audit_recorded"] is False
    else:
        assert answer.status_code == 503, answer.text
        assert answer.json()["error"]["code"] == "audit_unavailable"


# ---------- memberships ------------------------------------------------------


def _memberships(server: Server, ws_id: str) -> set[tuple[str, str]]:
    rows = workspace_store.list_memberships(
        scope_type="workspace", scope_id=ws_id, db_path=server.db
    )
    return {(row["principal"], row["role"]) for row in rows}


def test_membership_entries_name_actor_principal_workspace_and_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    ws_id = _workspace(server)
    url = MEMBERS.format(ws_id=ws_id)
    body = {"principal": "u@example.test", "role": "admin"}
    assert server.client.post(url, json=body).status_code == 201
    assert server.client.delete(f"{url}/u@example.test/admin").status_code == 200
    scope = {"scope_type": "workspace", "scope_id": ws_id, "role": "admin"}
    assert [
        (e.event_type.value, e.actor, e.resource_id, e.details) for e in _chained(server)
    ] == [
        ("membership.grant", ADMIN, "u@example.test", scope),
        ("membership.revoke", ADMIN, "u@example.test", scope),
    ]


def test_nothing_is_granted_or_issued_when_the_chain_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    ws_id = _workspace(server)
    server.block_chain()
    body = {"principal": "u@example.test", "role": "admin"}
    assert server.client.post(MEMBERS.format(ws_id=ws_id), json=body).status_code == 503
    assert server.client.post("/v0/service-accounts", json={"name": "ci"}).status_code == 503
    assert _memberships(server, ws_id) == set()
    assert workspace_store.list_service_accounts(db_path=server.db) == []


def test_access_is_taken_away_although_the_chain_takes_no_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    ws_id = _workspace(server)
    workspace_store.add_membership(
        "u@example.test", "workspace", ws_id, "writer", "seed", db_path=server.db
    )
    account = workspace_store.create_service_account("ci", "", "seed", db_path=server.db)
    rbac_store.assign_role("u@example.test", "writer", "seed", db_path=server.db)
    server.lose_chain_records()
    for answer in (
        server.client.delete(f"{MEMBERS.format(ws_id=ws_id)}/u@example.test/writer"),
        server.client.post(f"/v0/service-accounts/{account['id']}/disable"),
        server.client.delete("/v0/admin/roles/u@example.test/writer"),
    ):
        assert answer.status_code == 200, answer.text
        assert answer.json()["audit_recorded"] is False
    assert _memberships(server, ws_id) == set()
    stored = workspace_store.get_service_account(account["id"], db_path=server.db)
    assert stored is not None and stored["disabled"]
    assert rbac_store.get_roles("u@example.test", db_path=server.db) == []


# ---------- service accounts -------------------------------------------------


def test_service_account_entries_hold_identifiers_never_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    made = server.client.post("/v0/service-accounts", json={"name": "ci"}).json()
    account_id = made["service_account"]["id"]
    assert server.client.post(f"/v0/service-accounts/{account_id}/disable").status_code == 200
    details = {"subject": "svc:ci", "token_id": made["token_id"]}
    assert [
        (e.event_type.value, e.actor, e.resource_id, e.details) for e in _chained(server)
    ] == [
        ("service_account.create", ADMIN, account_id, details),
        ("service_account.disable", ADMIN, account_id, details),
    ]
    assert made["token"] not in server.chain.read_text()


def test_an_account_without_a_chain_entry_is_withdrawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    server.lose_chain_records()
    refused = server.client.post("/v0/service-accounts", json={"name": "ci"})
    assert refused.status_code == 503, refused.text
    assert refused.json()["error"]["code"] == "credential_withdrawn"
    assert "token" not in refused.json()
    assert workspace_store.list_service_accounts(db_path=server.db) == []


def test_a_withdrawn_account_is_withdrawn_in_the_chain_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, monkeypatch, ADMIN)
    server.lose_records()  # the dashboard log only
    assert server.client.post("/v0/service-accounts", json={"name": "ci"}).status_code == 503
    created, withdrawn = _chained(server)
    assert created.event_type.value == "service_account.create"
    assert withdrawn.event_type.value == "service_account.disable"
    assert withdrawn.details == {**created.details, "withdrawn": True}
    assert workspace_store.list_service_accounts(db_path=server.db) == []


# ---------- SCIM -------------------------------------------------------------


def _scim_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    return Server(
        tmp_path, monkeypatch, scim={"enabled": True, "group_role_map": {"engineers": "writer"}}
    )


def _changes(server: Server) -> list[tuple[str, str, Any]]:
    assert all(e.actor.startswith("scim-token:") for e in _chained(server))
    assert SCIM["Authorization"].split()[1] not in server.chain.read_text()
    return [(e.event_type.value, e.resource_id, e.details["role"]) for e in _chained(server)]


def test_roles_given_and_taken_by_scim_groups_are_chained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _scim_server(tmp_path, monkeypatch)
    member = server.user("m@example.test")
    group_id = server.group(member).json()["id"]
    assert server.client.delete(f"/scim/v2/Groups/{group_id}", headers=SCIM).status_code == 204
    assert _changes(server) == [
        ("role.assign", "m@example.test", "writer"),
        ("role.revoke", "m@example.test", "writer"),
    ]


def test_scim_deprovisioning_is_chained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = _scim_server(tmp_path, monkeypatch)
    ws_id = _workspace(server)
    member = server.user("m@example.test")
    rbac_store.assign_role("m@example.test", "reader", "seed", db_path=server.db)
    workspace_store.add_membership(
        "m@example.test", "workspace", ws_id, "auditor", "seed", db_path=server.db
    )
    assert server.client.delete(f"/scim/v2/Users/{member}", headers=SCIM).status_code == 204
    assert _changes(server) == [
        ("role.revoke", "m@example.test", "reader"),
        ("membership.revoke", "m@example.test", "auditor"),
    ]


def test_a_scim_change_stands_and_says_its_chain_entry_is_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _scim_server(tmp_path, monkeypatch)
    member = server.user("m@example.test")
    server.lose_chain_records()
    made = server.group(member)
    assert made.status_code == 201, made.text
    assert made.json()["audit_recorded"] is False
    assert rbac_store.get_roles("m@example.test", db_path=server.db) == ["writer"]
