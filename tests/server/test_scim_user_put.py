# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""``PUT /scim/v2/Users/{id}`` (RFC 7644 §3.5.1).

An Okta custom app sends every user update as a PUT, the deactivation included. The route
answered 405, so the user stayed active and kept the roles.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import rbac_store, scim_store, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ScimConfig, ServerConfig  # noqa: E402

TOKEN = "scim-" + "token-for-tests-0123456789"
USER_URN = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_URN = "urn:ietf:params:scim:schemas:core:2.0:Group"
ALICE = "alice@example.com"
FULL = {
    "externalId": "e-1", "displayName": "Alice",
    "emails": [{"value": ALICE, "primary": True}],
}


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture()
def client(db: Path) -> TestClient:
    config = ServerConfig(
        scim=ScimConfig(enabled=True, group_role_map={"Engineering": "writer"}), db_path=str(db)
    )
    config.scim_token = TOKEN
    return TestClient(
        create_app(config),
        raise_server_exceptions=False,
        headers={"Authorization": f"Bearer {TOKEN}"},
    )


def _create(client: TestClient, **attributes: Any) -> str:
    body = {"schemas": [USER_URN], "userName": ALICE, **attributes}
    answer = client.post("/scim/v2/Users", json=body)
    assert answer.status_code == 201, answer.text
    return str(answer.json()["id"])


def _put(client: TestClient, user_id: str, **attributes: Any) -> Any:
    body = {"schemas": [USER_URN], "userName": ALICE, **attributes}
    return client.put(f"/scim/v2/Users/{user_id}", json=body)


def _operations(db: Path) -> list[str]:
    events = scim_store.list_audit_events(subject=ALICE, db_path=db)
    return [e["operation"] for e in events if e["resource_type"] == "User"]


def test_put_deactivates_as_patch_does(client: TestClient, db: Path) -> None:
    user = _create(client, **FULL)
    rbac_store.assign_role(ALICE, "writer", "test", db_path=db)
    rbac_store.assign_role(ALICE, "auditor", "test", db_path=db)
    org = workspace_store.create_org("acme", "Acme", "test", db_path=db)
    workspace_store.add_membership(ALICE, "org", org["id"], "reader", "test", db_path=db)

    answer = _put(client, user, active=False, **FULL)

    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"] == "application/scim+json"
    assert answer.json()["active"] is False
    assert rbac_store.get_roles(ALICE, db_path=db) == []
    assert workspace_store.list_memberships(principal=ALICE, db_path=db) == []
    assert scim_store.is_deprovisioned(ALICE, db_path=db)
    assert _operations(db) == ["user.create", "user.deactivate"]
    event = scim_store.list_audit_events(subject=ALICE, db_path=db)[-1]
    assert (event["roles_before"], event["roles_after"]) == (["auditor", "writer"], [])


def test_put_reactivates_and_gives_the_group_role_back(client: TestClient, db: Path) -> None:
    user = _create(client)
    group = {"schemas": [GROUP_URN], "displayName": "Engineering", "members": [{"value": user}]}
    assert client.post("/scim/v2/Groups", json=group).status_code == 201
    assert _put(client, user, active=False).status_code == 200
    assert rbac_store.get_roles(ALICE, db_path=db) == []

    answer = _put(client, user, active=True)

    assert (answer.status_code, answer.json()["active"]) == (200, True), answer.text
    assert rbac_store.get_roles(ALICE, db_path=db) == ["writer"]
    assert _operations(db) == ["user.create", "user.deactivate", "user.update"]


def test_put_replaces_the_stored_attributes(client: TestClient) -> None:
    user = _create(client, **FULL)

    changed = _put(
        client, user, active=True, displayName="Alice B.", externalId="e-2", id="other",
        emails=[{"value": "b@example.com", "type": "work"}], name={"givenName": "Alice"},
    ).json()
    assert changed["id"] == user
    assert (changed["displayName"], changed["externalId"]) == ("Alice B.", "e-2")
    assert changed["emails"] == [{"value": "b@example.com"}]
    assert client.get(f"/scim/v2/Users/{user}").json() == changed

    cleared = _put(client, user, active=True).json()
    assert not {"displayName", "externalId", "emails"} & cleared.keys()


@pytest.mark.parametrize("active", [True, False])
def test_put_without_active_keeps_the_state(client: TestClient, active: bool) -> None:
    """A default of true would reactivate a user whose IdP sent only a new name."""
    user = _create(client, active=active)

    answer = _put(client, user, displayName="Alice")

    assert (answer.status_code, answer.json()["active"]) == (200, active), answer.text


def test_put_that_would_remove_the_last_admin_changes_nothing(
    client: TestClient, db: Path
) -> None:
    user = _create(client, **FULL)
    rbac_store.assign_role(ALICE, "admin", "test", db_path=db)

    answer = _put(client, user, active=False)

    assert (answer.status_code, answer.json()["scimType"]) == (409, "mutability"), answer.text
    assert rbac_store.get_roles(ALICE, db_path=db) == ["admin"]
    stored = client.get(f"/scim/v2/Users/{user}").json()
    assert (stored["active"], stored["displayName"]) == (True, "Alice")
    assert _operations(db) == ["user.create"]


def test_put_refuses_another_user_name(client: TestClient, db: Path) -> None:
    """The name is the subject of roles, tokens and keys: a 200 would say that they moved."""
    user = _create(client, **FULL)
    rbac_store.assign_role(ALICE, "writer", "test", db_path=db)

    answer = _put(client, user, userName="alice.b@example.com", active=True)

    assert (answer.status_code, answer.json()["scimType"]) == (400, "mutability"), answer.text
    stored = client.get(f"/scim/v2/Users/{user}").json()
    assert (stored["userName"], stored["displayName"]) == (ALICE, "Alice")
    assert rbac_store.get_roles(ALICE, db_path=db) == ["writer"]


def test_put_without_active_does_not_undo_a_deactivation_at_the_same_time(
    client: TestClient, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _create(client)
    read = scim_store.get_user

    def read_then_deactivated(user_id: str, **options: Any) -> Any:
        found = read(user_id, **options)
        monkeypatch.setattr(scim_store, "get_user", read)
        scim_store.update_user(user_id, changes={"active": False}, db_path=db)
        return found

    monkeypatch.setattr(scim_store, "get_user", read_then_deactivated)
    answer = _put(client, user, displayName="Alice")

    assert (answer.status_code, answer.json()["active"]) == (200, False), answer.text


@pytest.mark.parametrize("name", ["alice.b@example.com", "Alice@Example.com"])
def test_a_deactivation_counts_under_another_user_name(
    client: TestClient, db: Path, name: str
) -> None:
    """An IdP that renamed the user sends the new name from then on."""
    user = _create(client)
    rbac_store.assign_role(ALICE, "writer", "test", db_path=db)

    answer = _put(client, user, userName=name, active=False)

    assert answer.status_code == 200, answer.text
    assert (answer.json()["userName"], answer.json()["active"]) == (ALICE, False)
    assert rbac_store.get_roles(ALICE, db_path=db) == []


def test_put_reads_names_in_any_letter_case(client: TestClient, db: Path) -> None:
    user = _create(client)
    rbac_store.assign_role(ALICE, "writer", "test", db_path=db)
    body = {"Schemas": [USER_URN], "UserName": ALICE.upper(), "Active": False, "DISPLAYNAME": "A"}

    answer = client.put(f"/scim/v2/Users/{user}", json=body)

    assert answer.status_code == 200, answer.text
    assert (answer.json()["active"], answer.json()["displayName"]) == (False, "A")
    assert rbac_store.get_roles(ALICE, db_path=db) == []


def test_put_reads_the_full_name_of_active(client: TestClient, db: Path) -> None:
    """RFC 7644 §3.10."""
    user = _create(client)

    answer = _put(client, user, **{f"{USER_URN}:active": False})

    assert (answer.status_code, answer.json()["active"]) == (200, False), answer.text
    assert scim_store.is_deprovisioned(ALICE, db_path=db)


@pytest.mark.parametrize("text", ["False", "false"])
def test_put_deactivates_when_active_is_text(client: TestClient, db: Path, text: str) -> None:
    """Entra ID sends "True" and "False" in a PATCH, where they are read already."""
    user = _create(client)
    rbac_store.assign_role(ALICE, "writer", "test", db_path=db)

    answer = _put(client, user, userName="renamed@example.com", active=text)

    assert (answer.status_code, answer.json()["active"]) == (200, False), answer.text
    assert rbac_store.get_roles(ALICE, db_path=db) == []
    assert _put(client, user, active="True").json()["active"] is True


@pytest.mark.parametrize(("text", "active"), [("False", False), ("True", True)])
def test_create_reads_active_as_text(
    client: TestClient, db: Path, text: str, active: bool
) -> None:
    user = _create(client, active=text)

    assert client.get(f"/scim/v2/Users/{user}").json()["active"] is active
    assert scim_store.is_deprovisioned(ALICE, db_path=db) is not active


@pytest.mark.parametrize("attributes", [
    {"active": True, "Active": False}, {"isActive": False}, {"active ": False},
    {"active": True, f"{USER_URN}:active": False}, {USER_URN: {"active": False}},
    {USER_URN: {"isActive": False}},
    {"active": "no"}, {"active": ""}, {"active": 0}, {"active": None}, {"schemas": []}, {"userName": ""}, {"emails": "x"},
], ids=str)
def test_put_refuses_what_it_cannot_read(
    client: TestClient, db: Path, attributes: dict[str, Any]
) -> None:
    user = _create(client, **FULL)

    answer = _put(client, user, **attributes)

    assert (answer.status_code, answer.json()["status"]) == (400, "400"), answer.text
    assert client.get(f"/scim/v2/Users/{user}").json()["displayName"] == "Alice"
    assert _operations(db) == ["user.create"]


def test_put_needs_the_token_and_a_user(client: TestClient, db: Path) -> None:
    user = _create(client)
    missing = _put(client, "nobody", active=False)
    assert (missing.status_code, missing.json()["status"]) == (404, "404")
    assert scim_store.list_users(db_path=db)[0] == 1  # a PUT creates nobody

    client.headers["Authorization"] = "Bearer wrong"
    assert _put(client, user, active=False).status_code == 401
    assert not scim_store.is_deprovisioned(ALICE, db_path=db)


def test_put_is_404_while_scim_is_off(db: Path) -> None:
    off = TestClient(create_app(ServerConfig(db_path=str(db))), raise_server_exceptions=False)
    assert _put(off, "any", active=False).status_code == 404
