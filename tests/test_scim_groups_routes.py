"""ADR-0139 D3 / ADR-0190 — SCIM /scim/v2/Groups route-wiring (backlog A6).

Drives the real FastAPI app: creating a group grants the mapped RBAC role to its
members; removing a member (or deleting the group) revokes only SCIM-owned roles;
manual grants and unmapped groups are respected; the last-admin guard holds.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import rbac_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ScimConfig, ServerConfig  # noqa: E402

SCIM_TOKEN = "test-provisioning-token"
USER_URN = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_URN = "urn:ietf:params:scim:schemas:core:2.0:Group"
PATCH_OP_URN = "urn:ietf:params:scim:api:messages:2.0:PatchOp"

_MAP = {"Engineering": "writer", "SRE-Admins": "admin"}


def _make_client(tmp_path: Path) -> TestClient:
    cfg = ServerConfig(
        scim=ScimConfig(enabled=True, group_role_map=_MAP),
    )
    cfg.scim_token = SCIM_TOKEN
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _hdrs() -> dict[str, str]:
    return {"Authorization": f"Bearer {SCIM_TOKEN}"}


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return _make_client(tmp_path)


def _create_user(client: TestClient, user_name: str) -> dict[str, Any]:
    resp = client.post(
        "/scim/v2/Users",
        json={"schemas": [USER_URN], "userName": user_name, "active": True},
        headers=_hdrs(),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_group(
    client: TestClient, display_name: str, member_ids: list[str]
) -> dict[str, Any]:
    resp = client.post(
        "/scim/v2/Groups",
        json={
            "schemas": [GROUP_URN],
            "displayName": display_name,
            "members": [{"value": mid} for mid in member_ids],
        },
        headers=_hdrs(),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_groups_disabled_returns_404(tmp_path: Path) -> None:
    cfg = ServerConfig()  # scim disabled
    c = TestClient(create_app(cfg), raise_server_exceptions=False)
    assert c.get("/scim/v2/Groups", headers=_hdrs()).status_code == 404


def test_create_group_grants_mapped_role_to_members(client: TestClient) -> None:
    user = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [user["id"]])

    assert group["displayName"] == "Engineering"
    assert "writer" in rbac_store.get_roles("alice@example.com")
    assert (
        rbac_store.get_assigned_by("alice@example.com", "writer")
        == "scim:group"
    )


def test_unmapped_group_grants_no_role(client: TestClient) -> None:
    user = _create_user(client, "bob@example.com")
    _create_group(client, "Some-Unmapped-Group", [user["id"]])
    assert rbac_store.get_roles("bob@example.com") == []


def test_patch_remove_member_revokes_the_scim_role(client: TestClient) -> None:
    user = _create_user(client, "carol@example.com")
    group = _create_group(client, "Engineering", [user["id"]])
    assert "writer" in rbac_store.get_roles("carol@example.com")

    resp = client.patch(
        f"/scim/v2/Groups/{group['id']}",
        json={
            "schemas": [PATCH_OP_URN],
            "Operations": [{"op": "remove", "path": f'members[value eq "{user["id"]}"]'}],
        },
        headers=_hdrs(),
    )
    assert resp.status_code == 200, resp.text
    assert "writer" not in rbac_store.get_roles("carol@example.com")


def test_delete_group_revokes_member_roles(client: TestClient) -> None:
    user = _create_user(client, "dan@example.com")
    group = _create_group(client, "Engineering", [user["id"]])
    assert "writer" in rbac_store.get_roles("dan@example.com")

    assert client.delete(f"/scim/v2/Groups/{group['id']}", headers=_hdrs()).status_code == 204
    assert "writer" not in rbac_store.get_roles("dan@example.com")


def test_get_group_returns_resource(client: TestClient) -> None:
    user = _create_user(client, "erin@example.com")
    group = _create_group(client, "Engineering", [user["id"]])
    resp = client.get(f"/scim/v2/Groups/{group['id']}", headers=_hdrs())
    assert resp.status_code == 200
    body = resp.json()
    assert body["displayName"] == "Engineering"
    assert body["members"][0]["value"] == user["id"]


# ---------------------------------------------------------------------------
# PUT /scim/v2/Groups/{id} — RFC 7644 §3.5.1 full replace (ADR-0139 leftover)
# ---------------------------------------------------------------------------


def _put_group(
    client: TestClient,
    group_id: str,
    display_name: str,
    member_ids: list[str],
) -> Any:
    return client.put(
        f"/scim/v2/Groups/{group_id}",
        json={
            "schemas": [GROUP_URN],
            "displayName": display_name,
            "members": [{"value": mid} for mid in member_ids],
        },
        headers=_hdrs(),
    )


def test_put_replaces_members_and_reconciles_roles(client: TestClient) -> None:
    alice = _create_user(client, "put-alice@example.com")
    bob = _create_user(client, "put-bob@example.com")
    group = _create_group(client, "Engineering", [alice["id"]])
    assert "writer" in rbac_store.get_roles("put-alice@example.com")

    resp = _put_group(client, group["id"], "Engineering", [bob["id"]])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [m["value"] for m in body["members"]] == [bob["id"]]
    # Removed member loses the SCIM-owned grant; added member gains it.
    assert "writer" not in rbac_store.get_roles("put-alice@example.com")
    assert "writer" in rbac_store.get_roles("put-bob@example.com")
    assert rbac_store.get_assigned_by("put-bob@example.com", "writer") == "scim:group"


def test_put_preserves_manual_grant_of_removed_member(client: TestClient) -> None:
    carol = _create_user(client, "put-carol@example.com")
    rbac_store.assign_role("put-carol@example.com", "writer", "operator-admin")
    group = _create_group(client, "Engineering", [carol["id"]])

    resp = _put_group(client, group["id"], "Engineering", [])
    assert resp.status_code == 200, resp.text
    # The operator's grant survives — SCIM never owned that row (ADR-0190).
    assert "writer" in rbac_store.get_roles("put-carol@example.com")
    assert (
        rbac_store.get_assigned_by("put-carol@example.com", "writer")
        == "operator-admin"
    )


def test_put_removing_last_admin_member_refused_409(client: TestClient) -> None:
    dana = _create_user(client, "put-dana@example.com")
    group = _create_group(client, "SRE-Admins", [dana["id"]])
    assert "admin" in rbac_store.get_roles("put-dana@example.com")

    resp = _put_group(client, group["id"], "SRE-Admins", [])
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["scimType"] == "mutability"
    # ADR-0060: the refused revoke leaves the admin role in place.
    assert "admin" in rbac_store.get_roles("put-dana@example.com")


def test_put_display_name_rename_remaps_member_roles(client: TestClient) -> None:
    erin = _create_user(client, "put-erin@example.com")
    other_admin = _create_user(client, "put-other-admin@example.com")
    _create_group(client, "SRE-Admins", [other_admin["id"]])  # keeps an admin around
    group = _create_group(client, "Engineering", [erin["id"]])
    assert "writer" in rbac_store.get_roles("put-erin@example.com")

    resp = _put_group(client, group["id"], "SRE-Admins", [erin["id"]])
    assert resp.status_code == 200, resp.text
    assert resp.json()["displayName"] == "SRE-Admins"
    roles = rbac_store.get_roles("put-erin@example.com")
    assert "admin" in roles
    assert "writer" not in roles


def test_put_rename_to_unmapped_group_revokes_scim_role(client: TestClient) -> None:
    frank = _create_user(client, "put-frank@example.com")
    group = _create_group(client, "Engineering", [frank["id"]])
    resp = _put_group(client, group["id"], "Some-Unmapped-Group", [frank["id"]])
    assert resp.status_code == 200, resp.text
    assert "writer" not in rbac_store.get_roles("put-frank@example.com")


def test_put_missing_group_returns_404(client: TestClient) -> None:
    resp = _put_group(client, "does-not-exist", "Engineering", [])
    assert resp.status_code == 404
    assert resp.json()["schemas"] == ["urn:ietf:params:scim:api:messages:2.0:Error"]


def test_put_malformed_payload_400(client: TestClient) -> None:
    user = _create_user(client, "put-gail@example.com")
    group = _create_group(client, "Engineering", [user["id"]])
    resp = client.put(
        f"/scim/v2/Groups/{group['id']}",
        json={"schemas": [GROUP_URN]},  # missing displayName
        headers=_hdrs(),
    )
    assert resp.status_code == 400
    assert resp.json()["scimType"] == "invalidValue"
    # Nothing mutated: membership and the member's role are untouched.
    assert "writer" in rbac_store.get_roles("put-gail@example.com")


def test_deleting_group_preserves_a_manually_granted_role(client: TestClient) -> None:
    user = _create_user(client, "frank@example.com")
    # Operator grants writer directly, independent of SCIM.
    rbac_store.assign_role("frank@example.com", "writer", "operator-admin")
    group = _create_group(client, "Engineering", [user["id"]])  # SCIM also maps writer
    client.delete(f"/scim/v2/Groups/{group['id']}", headers=_hdrs())
    # The operator's grant survives — SCIM never owned that row.
    assert "writer" in rbac_store.get_roles("frank@example.com")
    assert (
        rbac_store.get_assigned_by("frank@example.com", "writer")
        == "operator-admin"
    )


# --- server-02/03 review: an inactive user is never granted a role ----------


def _patch_group(client: TestClient, group_id: str, op: str, path: str, value: Any = None) -> None:
    operation: dict[str, Any] = {"op": op, "path": path}
    if value is not None:
        operation["value"] = value
    resp = client.patch(
        f"/scim/v2/Groups/{group_id}",
        json={"schemas": [PATCH_OP_URN], "Operations": [operation]},
        headers=_hdrs(),
    )
    assert resp.status_code in (200, 204), resp.text


def test_user_provisioned_inactive_gets_no_role_from_a_mapped_group(client: TestClient) -> None:
    rbac_store.assign_role("root@example.com", "admin", "bootstrap")  # keeps the last-admin guard quiet
    resp = client.post(
        "/scim/v2/Users",
        json={"schemas": [USER_URN], "userName": "mallory@example.com", "active": False},
        headers=_hdrs(),
    )
    assert resp.status_code == 201, resp.text
    _create_group(client, "SRE-Admins", [resp.json()["id"]])
    assert rbac_store.get_roles("mallory@example.com") == []


def test_deactivated_user_readded_to_a_group_gets_no_role_back(client: TestClient) -> None:
    rbac_store.assign_role("root@example.com", "admin", "bootstrap")
    alice = _create_user(client, "alice@example.com")
    group = _create_group(client, "SRE-Admins", [alice["id"]])
    assert "admin" in rbac_store.get_roles("alice@example.com")

    resp = client.patch(
        f"/scim/v2/Users/{alice['id']}",
        json={
            "schemas": [PATCH_OP_URN],
            "Operations": [{"op": "replace", "path": "active", "value": False}],
        },
        headers=_hdrs(),
    )
    assert resp.status_code == 200, resp.text
    assert rbac_store.get_roles("alice@example.com") == []

    _patch_group(client, group["id"], "remove", f'members[value eq "{alice["id"]}"]')
    _patch_group(client, group["id"], "add", "members", [{"value": alice["id"]}])
    assert rbac_store.get_roles("alice@example.com") == []


def test_reactivation_restores_the_roles_of_the_users_groups(client: TestClient) -> None:
    rbac_store.assign_role("root@example.com", "admin", "bootstrap")
    bob = _create_user(client, "bob@example.com")
    _create_group(client, "Engineering", [bob["id"]])

    def set_active(value: bool) -> None:
        resp = client.patch(
            f"/scim/v2/Users/{bob['id']}",
            json={
                "schemas": [PATCH_OP_URN],
                "Operations": [{"op": "replace", "path": "active", "value": value}],
            },
            headers=_hdrs(),
        )
        assert resp.status_code == 200, resp.text

    set_active(False)
    assert rbac_store.get_roles("bob@example.com") == []
    set_active(True)
    assert rbac_store.get_roles("bob@example.com") == ["writer"]


# review server-20: PATCH/DELETE (and PUT) committed the membership change and
# only then hit the last-admin 409, so the IdP saw a failure while the group had
# already changed — SCIM state and RBAC diverged until the next sync.


def _members(client: TestClient, group_id: str) -> list[str]:
    resp = client.get(f"/scim/v2/Groups/{group_id}", headers=_hdrs())
    assert resp.status_code == 200, resp.text
    return [m["value"] for m in resp.json()["members"]]


def test_patch_removing_the_last_admin_is_refused_before_any_change(
    client: TestClient,
) -> None:
    fay = _create_user(client, "last-fay@example.com")
    group = _create_group(client, "SRE-Admins", [fay["id"]])
    resp = client.patch(
        f"/scim/v2/Groups/{group['id']}",
        json={"schemas": [PATCH_OP_URN],
              "Operations": [{"op": "remove", "path": f'members[value eq "{fay["id"]}"]'}]},
        headers=_hdrs(),
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["scimType"] == "mutability"
    assert _members(client, group["id"]) == [fay["id"]]
    assert "admin" in rbac_store.get_roles("last-fay@example.com")


def test_deleting_the_last_admins_group_is_refused_before_any_change(
    client: TestClient,
) -> None:
    gus = _create_user(client, "last-gus@example.com")
    group = _create_group(client, "SRE-Admins", [gus["id"]])
    resp = client.delete(f"/scim/v2/Groups/{group['id']}", headers=_hdrs())
    assert resp.status_code == 409, resp.text
    assert _members(client, group["id"]) == [gus["id"]]
    assert "admin" in rbac_store.get_roles("last-gus@example.com")


def test_put_removing_the_last_admin_leaves_the_membership_unchanged(
    client: TestClient,
) -> None:
    hal = _create_user(client, "last-hal@example.com")
    group = _create_group(client, "SRE-Admins", [hal["id"]])
    assert _put_group(client, group["id"], "SRE-Admins", []).status_code == 409
    assert _members(client, group["id"]) == [hal["id"]]


def test_removing_an_admin_while_another_remains_is_allowed(client: TestClient) -> None:
    ivy = _create_user(client, "last-ivy@example.com")
    jon = _create_user(client, "last-jon@example.com")
    group = _create_group(client, "SRE-Admins", [ivy["id"], jon["id"]])
    _patch_group(client, group["id"], "remove", f'members[value eq "{ivy["id"]}"]')
    assert _members(client, group["id"]) == [jon["id"]]
    assert "admin" not in rbac_store.get_roles("last-ivy@example.com")


def test_a_malformed_patch_operation_applies_none_of_them(client: TestClient) -> None:
    kim = _create_user(client, "patch-kim@example.com")
    group = _create_group(client, "Engineering", [])
    resp = client.patch(
        f"/scim/v2/Groups/{group['id']}",
        json={"schemas": [PATCH_OP_URN], "Operations": [
            {"op": "add", "path": "members", "value": [{"value": kim["id"]}]},
            {"op": "replace", "path": "displayName", "value": "x"},
        ]},
        headers=_hdrs(),
    )
    assert resp.status_code == 400, resp.text
    assert _members(client, group["id"]) == []
    assert "writer" not in rbac_store.get_roles("patch-kim@example.com")


# A group PATCH must do what it answers. Entra ID removes a member with ``path: members`` and the
# member in ``value``; RFC 7644 §3.5.2.2 removes every member with that path alone. Both were a
# 400, so a person removed in the identity provider kept the role here.


def _patch(client: TestClient, group_id: str, *operations: Any) -> Any:
    return client.patch(
        f"/scim/v2/Groups/{group_id}",
        json={"schemas": [PATCH_OP_URN], "Operations": list(operations)},
        headers=_hdrs(),
    )


@pytest.mark.parametrize("as_list", [True, False], ids=["list", "one-object"])
def test_removing_a_member_named_in_value_revokes_only_that_role(
    client: TestClient, as_list: bool
) -> None:
    alice = _create_user(client, "alice@example.com")
    bob = _create_user(client, "bob@example.com")
    group = _create_group(client, "Engineering", [alice["id"], bob["id"]])

    entry = {"value": alice["id"]}
    resp = _patch(
        client,
        group["id"],
        {"op": "Remove", "path": "members", "value": [entry] if as_list else entry},
    )

    assert resp.status_code == 200, resp.text
    assert [m["value"] for m in resp.json()["members"]] == [bob["id"]]
    assert "writer" not in rbac_store.get_roles("alice@example.com")
    assert "writer" in rbac_store.get_roles("bob@example.com")


def test_removing_members_without_a_value_empties_the_group(client: TestClient) -> None:
    alice = _create_user(client, "alice@example.com")
    bob = _create_user(client, "bob@example.com")
    group = _create_group(client, "Engineering", [alice["id"]])

    # In request order: bob, added first, is removed as well.
    resp = _patch(
        client,
        group["id"],
        {"op": "add", "path": "members", "value": [{"value": bob["id"]}]},
        {"op": "remove", "path": "members"},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["members"] == []
    for name in ("alice@example.com", "bob@example.com"):
        assert "writer" not in rbac_store.get_roles(name)


def test_emptying_the_last_admins_group_is_refused(client: TestClient) -> None:
    user = _create_user(client, "root@example.com")
    group = _create_group(client, "SRE-Admins", [user["id"]])

    resp = _patch(client, group["id"], {"op": "remove", "path": "members"})

    assert resp.status_code == 409, resp.text
    assert "admin" in rbac_store.get_roles("root@example.com")
    stored = client.get(f"/scim/v2/Groups/{group['id']}", headers=_hdrs()).json()
    assert [m["value"] for m in stored["members"]] == [user["id"]]


def test_adding_one_member_as_an_object_adds_it(client: TestClient) -> None:
    user = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [])

    resp = _patch(
        client, group["id"], {"op": "add", "path": "members", "value": {"value": user["id"]}}
    )

    assert resp.status_code == 200, resp.text
    assert [m["value"] for m in resp.json()["members"]] == [user["id"]]
    assert "writer" in rbac_store.get_roles("alice@example.com")


@pytest.mark.parametrize("op", ["add", "remove"])
@pytest.mark.parametrize(
    "value",
    ["alice", [{"display": "alice"}], ["alice"], [{"value": 5}], {}],
    ids=["text", "no-value", "bare-id", "number", "empty-object"],
)
def test_a_member_that_cannot_be_read_is_refused(client: TestClient, op: str, value: Any) -> None:
    """An answer of 200 would tell the identity provider that the change was made."""
    user = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [user["id"]])

    resp = _patch(client, group["id"], {"op": op, "path": "members", "value": value})

    assert (resp.status_code, resp.json()["scimType"]) == (400, "invalidValue"), resp.text
    assert "writer" in rbac_store.get_roles("alice@example.com")


def test_a_null_value_does_not_empty_the_group(client: TestClient) -> None:
    """Only a ``remove`` without a ``value`` removes them all; ``null`` can be a client's bug."""
    user = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [user["id"]])

    resp = _patch(client, group["id"], {"op": "remove", "path": "members", "value": None})

    assert (resp.status_code, resp.json()["scimType"]) == (400, "invalidValue"), resp.text
    stored = client.get(f"/scim/v2/Groups/{group['id']}", headers=_hdrs()).json()
    assert [m["value"] for m in stored["members"]] == [user["id"]]
    assert "writer" in rbac_store.get_roles("alice@example.com")


@pytest.mark.parametrize("key", ["Value", "VALUE", "values", "members"])
def test_a_remove_with_an_unknown_key_does_not_empty_the_group(client: TestClient, key: str) -> None:
    """It can be a misspelt ``value``: the client may have meant one member, not all."""
    alice = _create_user(client, "alice@example.com")
    bob = _create_user(client, "bob@example.com")
    group = _create_group(client, "Engineering", [alice["id"], bob["id"]])

    resp = _patch(
        client, group["id"], {"op": "remove", "path": "members", key: [{"value": alice["id"]}]}
    )

    assert (resp.status_code, resp.json()["scimType"]) == (400, "invalidSyntax"), resp.text
    assert repr(key) in resp.json()["detail"]
    stored = client.get(f"/scim/v2/Groups/{group['id']}", headers=_hdrs()).json()
    assert len(stored["members"]) == 2
    assert "writer" in rbac_store.get_roles("alice@example.com")
    assert "writer" in rbac_store.get_roles("bob@example.com")


@pytest.mark.parametrize("value", [{}, {"value": None}], ids=["absent", "null"])
def test_an_add_that_names_nobody_is_refused(client: TestClient, value: dict[str, Any]) -> None:
    """RFC 7644 §3.5.2.1 requires a ``value``; a 200 would say that somebody was added."""
    group = _create_group(client, "Engineering", [])

    resp = _patch(client, group["id"], {"op": "add", "path": "members", **value})

    assert (resp.status_code, resp.json()["scimType"]) == (400, "invalidValue"), resp.text


def _put_raw(client: TestClient, group_id: str, **attributes: Any) -> Any:
    body = {"schemas": [GROUP_URN], **attributes}
    return client.put(f"/scim/v2/Groups/{group_id}", json=body, headers=_hdrs())


@pytest.mark.parametrize("key", ["Members", "MEMBERS"])
def test_put_reads_members_in_any_letter_case(client: TestClient, key: str) -> None:
    """RFC 7643 §2.1: attribute names are case insensitive. It emptied the group."""
    alice = _create_user(client, "alice@example.com")
    bob = _create_user(client, "bob@example.com")
    group = _create_group(client, "Engineering", [alice["id"], bob["id"]])

    resp = _put_raw(
        client, group["id"], displayName="Engineering", **{key: [{"value": alice["id"]}]}
    )

    assert resp.status_code == 200, resp.text
    assert [m["value"] for m in resp.json()["members"]] == [alice["id"]]
    assert "writer" in rbac_store.get_roles("alice@example.com")
    assert rbac_store.get_roles("bob@example.com") == []


def test_create_reads_group_attributes_in_any_letter_case(client: TestClient) -> None:
    alice = _create_user(client, "alice@example.com")

    resp = client.post(
        "/scim/v2/Groups",
        json={"Schemas": [GROUP_URN], "DisplayName": "Engineering", "ExternalID": "e-1",
              "Members": [{"value": alice["id"]}]},
        headers=_hdrs(),
    )

    assert resp.status_code == 201, resp.text
    assert (resp.json()["displayName"], resp.json()["externalId"]) == ("Engineering", "e-1")
    assert [m["value"] for m in resp.json()["members"]] == [alice["id"]]
    assert "writer" in rbac_store.get_roles("alice@example.com")


def test_put_refuses_members_in_two_spellings(client: TestClient) -> None:
    """Which list counts would be a guess, and it decides who has the role."""
    alice = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [alice["id"]])

    resp = _put_raw(
        client, group["id"], displayName="Engineering", members=[], Members=[{"value": alice["id"]}]
    )

    assert (resp.status_code, resp.json()["scimType"]) == (400, "invalidSyntax"), resp.text
    assert "'members'" in resp.json()["detail"]
    stored = client.get(f"/scim/v2/Groups/{group['id']}", headers=_hdrs()).json()
    assert [m["value"] for m in stored["members"]] == [alice["id"]]
    assert "writer" in rbac_store.get_roles("alice@example.com")


@pytest.mark.parametrize("key", ["urn:example:2.0:Group:members", "members ", "\u00a0Members", "groupMembers"])
def test_a_misspelt_members_key_is_refused(client: TestClient, key: str) -> None:
    """It was ignored: a PUT then emptied the group, a create left it empty."""
    alice = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [alice["id"]])
    named = {key: [{"value": alice["id"]}]}

    put = _put_raw(client, group["id"], displayName="Renamed", **named)
    created = client.post(
        "/scim/v2/Groups",
        json={"schemas": [GROUP_URN], "displayName": "Second", **named},
        headers=_hdrs(),
    )

    for resp in (put, created):
        assert (resp.status_code, resp.json()["scimType"]) == (400, "invalidSyntax"), resp.text
        assert repr(key[:64]) in resp.json()["detail"]
    stored = client.get("/scim/v2/Groups", headers=_hdrs()).json()["Resources"]
    assert [(g["displayName"], len(g["members"])) for g in stored] == [("Engineering", 1)]
    assert "writer" in rbac_store.get_roles("alice@example.com")


def test_an_extension_beside_members_is_still_ignored(client: TestClient) -> None:
    alice = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [])

    resp = _put_raw(
        client, group["id"], displayName="Engineering", members=[{"value": alice["id"]}],
        **{"urn:example:2.0:Group:externalMembers": []},
    )

    assert resp.status_code == 200, resp.text
    assert [m["value"] for m in resp.json()["members"]] == [alice["id"]]


def test_put_without_any_members_key_empties_the_group(client: TestClient) -> None:
    alice = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [alice["id"]])

    resp = _put_raw(client, group["id"], displayName="Engineering", externalId="e-1")

    assert (resp.status_code, resp.json()["members"]) == (200, []), resp.text


def test_put_reads_the_full_name_of_members(client: TestClient) -> None:
    """RFC 7644 §3.10: ``urn:ietf:params:scim:schemas:core:2.0:Group:members`` is ``members``."""
    alice = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [])

    resp = _put_raw(
        client, group["id"], displayName="Engineering",
        **{f"{GROUP_URN}:members": [{"value": alice["id"]}]},
    )

    assert resp.status_code == 200, resp.text
    assert [m["value"] for m in resp.json()["members"]] == [alice["id"]]


@pytest.mark.parametrize("own", [{}, {"members": []}], ids=["alone", "beside-members"])
def test_members_below_the_schema_name_are_refused(client: TestClient, own: dict[str, Any]) -> None:
    """They were ignored, and the PUT emptied the group."""
    alice = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [alice["id"]])

    resp = _put_raw(
        client, group["id"], displayName="Engineering", **own,
        **{GROUP_URN: {"members": [{"value": alice["id"]}]}},
    )

    assert (resp.status_code, resp.json().get("scimType")) == (400, "invalidSyntax"), resp.text
    assert "top level" in resp.json()["detail"]
    assert "writer" in rbac_store.get_roles("alice@example.com")


@pytest.mark.parametrize("key", ["groupMembers", "members "])
def test_a_misspelt_members_key_below_the_schema_name_is_refused(
    client: TestClient, key: str
) -> None:
    alice = _create_user(client, "alice@example.com")
    group = _create_group(client, "Engineering", [alice["id"]])
    below = {GROUP_URN: {key: [{"value": alice["id"]}]}}

    refused = _put_raw(client, group["id"], displayName="Engineering", **below)
    ignored = _put_raw(
        client, group["id"], displayName="Engineering", members=[{"value": alice["id"]}], **below
    )

    assert (refused.status_code, refused.json().get("scimType")) == (400, "invalidSyntax")
    assert repr(key) in refused.json()["detail"]
    assert (ignored.status_code, len(ignored.json()["members"])) == (200, 1), ignored.text
    assert "writer" in rbac_store.get_roles("alice@example.com")


# A retry finds the removed members by reading the saved group, so a request that fails part
# way must not have saved the removal already.


@pytest.mark.parametrize("method", ["put", "patch-remove-all", "delete"])
def test_a_retried_removal_revokes_the_role_from_every_removed_member(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    names = ["retry-ann@example.com", "retry-ben@example.com"]
    ids = [_create_user(client, name)["id"] for name in names]
    group = _create_group(client, "Engineering", ids)

    def send() -> int:
        if method == "put":
            return _put_group(client, group["id"], "Engineering", []).status_code
        if method == "delete":
            return client.delete(f"/scim/v2/Groups/{group['id']}", headers=_hdrs()).status_code
        return _patch(client, group["id"], {"op": "remove", "path": "members"}).status_code

    real = rbac_store.revoke_role
    calls: list[str] = []

    def fail_on_the_second(subject: str, role: str, **kwargs: Any) -> Any:
        calls.append(subject)
        if len(calls) == 2:
            raise RuntimeError("the database is locked")
        return real(subject, role, **kwargs)

    monkeypatch.setattr(rbac_store, "revoke_role", fail_on_the_second)
    assert send() == 500
    assert sorted(_members(client, group["id"])) == sorted(ids)

    assert send() in (200, 204)
    assert [rbac_store.get_roles(name) for name in names] == [[], []]
