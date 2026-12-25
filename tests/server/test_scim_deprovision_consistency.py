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

"""A de-provisioned SCIM user holds no role and does not count as an admin."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import rbac_store, scim_store, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ScimConfig, ServerConfig  # noqa: E402

TOKEN = "scim-" + "token-for-tests-0123456789"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
USER_URN = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_URN = "urn:ietf:params:scim:schemas:core:2.0:Group"
PATCH_URN = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
ALICE = "alice@example.com"
BOSS = "boss@example.com"


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture()
def client(db: Path) -> TestClient:
    config = ServerConfig(
        scim=ScimConfig(enabled=True, group_role_map={"Engineering": "writer", "Ops": "admin"}),
        db_path=str(db),
    )
    config.scim_token = TOKEN
    return TestClient(create_app(config), raise_server_exceptions=False, headers=HEADERS)


def _create(client: TestClient, name: str = ALICE) -> str:
    answer = client.post("/scim/v2/Users", json={"schemas": [USER_URN], "userName": name})
    assert answer.status_code == 201, answer.text
    return str(answer.json()["id"])


def _group(client: TestClient, name: str, *members: str) -> str:
    body = {"schemas": [GROUP_URN], "displayName": name, "members": [{"value": m} for m in members]}
    answer = client.post("/scim/v2/Groups", json=body)
    assert answer.status_code == 201, answer.text
    return str(answer.json()["id"])


def _body(method: str, active: bool, name: str = ALICE) -> dict[str, Any]:
    if method == "PUT":
        return {"schemas": [USER_URN], "userName": name, "active": active}
    operation = {"op": "replace", "path": "active", "value": active}
    return {"schemas": [PATCH_URN], "Operations": [operation]}


def _set_active(
    client: TestClient, user: str, active: bool, *, method: str = "PATCH", name: str = ALICE
) -> Any:
    return client.request(method, f"/scim/v2/Users/{user}", json=_body(method, active, name))


def _answer_with_a_late_body(
    client: TestClient, method: str, url: str, body: dict[str, Any], meanwhile: dict[str, Any]
) -> int:
    """Send *body*, but let the PATCH *meanwhile* finish before the body has arrived."""

    async def run() -> int:
        started, finish = asyncio.Event(), asyncio.Event()

        async def late() -> AsyncIterator[bytes]:
            data = json.dumps(body).encode()
            yield data[:5]
            started.set()  # the server has asked for the rest
            await finish.wait()
            yield data[5:]

        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=HEADERS
        ) as http:
            slow = asyncio.create_task(http.request(method, url, content=late()))
            await asyncio.wait_for(started.wait(), 30)
            other = await http.patch(url, json=meanwhile)
            assert other.status_code == 200, other.text
            finish.set()
            return (await slow).status_code

    return asyncio.run(run())


@pytest.mark.parametrize("method", ["PUT", "PATCH"])
@pytest.mark.parametrize("active", [False, True])
def test_a_late_body_acts_on_the_state_of_now(
    client: TestClient, db: Path, method: str, active: bool
) -> None:
    user = _create(client)
    _group(client, "Engineering", user)
    if not active:
        assert _set_active(client, user, False).status_code == 200

    url, body = f"/scim/v2/Users/{user}", _body(method, active)
    assert _answer_with_a_late_body(client, method, url, body, _body("PATCH", not active)) == 200

    assert client.get(f"/scim/v2/Users/{user}").json()["active"] is active
    assert rbac_store.get_roles(ALICE, db_path=db) == (["writer"] if active else [])


@pytest.mark.parametrize("method", ["PUT", "PATCH"])
def test_a_repeated_deactivation_revokes_what_was_given_since(
    client: TestClient, db: Path, method: str
) -> None:
    user = _create(client)
    assert _set_active(client, user, False).status_code == 200
    rbac_store.assign_role(ALICE, "writer", "test", db_path=db)
    org = workspace_store.create_org("acme", "Acme", "test", db_path=db)
    workspace_store.add_membership(ALICE, "org", org["id"], "reader", "test", db_path=db)

    assert _set_active(client, user, False, method=method).status_code == 200

    assert rbac_store.get_roles(ALICE, db_path=db) == []
    assert workspace_store.list_memberships(principal=ALICE, db_path=db) == []
    event = scim_store.list_audit_events(subject=ALICE, db_path=db)[-1]
    assert (event["operation"], event["roles_before"], event["roles_after"]) == (
        "user.deactivate", ["writer"], [],
    )


def test_a_repeated_deactivation_with_nothing_to_revoke_is_an_update(
    client: TestClient, db: Path
) -> None:
    user = _create(client)
    assert _set_active(client, user, False).status_code == 200
    assert _set_active(client, user, False).status_code == 200
    operations = [e["operation"] for e in scim_store.list_audit_events(subject=ALICE, db_path=db)]
    assert operations == ["user.create", "user.deactivate", "user.update"]


def _boss_and_a_blocked_admin(client: TestClient, db: Path, how: str) -> str:
    """BOSS is an admin who can log in; ALICE has the role but is de-provisioned."""
    boss, alice = _create(client, BOSS), _create(client)
    rbac_store.assign_role(BOSS, "admin", "test", db_path=db)
    if how == "deleted":
        assert client.delete(f"/scim/v2/Users/{alice}").status_code == 204
    else:
        assert _set_active(client, alice, False).status_code == 200
    rbac_store.assign_role(ALICE, "admin", "test", db_path=db)
    return boss


@pytest.mark.parametrize("how", ["inactive", "deleted"])
def test_a_deprovisioned_admin_is_not_the_other_admin(
    client: TestClient, db: Path, how: str
) -> None:
    boss = _boss_and_a_blocked_admin(client, db, how)

    answer = _set_active(client, boss, False)

    assert (answer.status_code, answer.json()["scimType"]) == (409, "mutability"), answer.text
    assert client.get(f"/scim/v2/Users/{boss}").json()["active"] is True
    assert rbac_store.get_roles(BOSS, db_path=db) == ["admin"]
    with pytest.raises(rbac_store.LastAdminError):
        rbac_store.revoke_role(BOSS, "admin", db_path=db)
    assert rbac_store.revoke_role(BOSS, "admin", db_path=db, oidc_configured=True)


def test_a_group_change_does_not_count_a_deprovisioned_admin(client: TestClient, db: Path) -> None:
    boss, alice = _create(client, BOSS), _create(client)
    group = _group(client, "Ops", boss)
    assert _set_active(client, alice, False).status_code == 200
    rbac_store.assign_role(ALICE, "admin", "test", db_path=db)

    assert client.delete(f"/scim/v2/Groups/{group}").status_code == 409

    assert client.get(f"/scim/v2/Groups/{group}").json()["members"] == [{"value": boss}]
    assert rbac_store.get_roles(BOSS, db_path=db) == ["admin"]


def test_the_role_of_a_deprovisioned_admin_can_be_revoked(client: TestClient, db: Path) -> None:
    """It is no way in any more, so a repeated deactivation is not refused for it."""
    alice = _create(client)
    assert _set_active(client, alice, False).status_code == 200
    rbac_store.assign_role(ALICE, "admin", "test", db_path=db)

    assert _set_active(client, alice, False).status_code == 200

    assert rbac_store.get_roles(ALICE, db_path=db) == []


def test_the_guard_works_in_a_registry_without_scim(db: Path) -> None:
    rbac_store.assign_role(BOSS, "admin", "test", db_path=db)
    with pytest.raises(rbac_store.LastAdminError):
        rbac_store.revoke_role(BOSS, "admin", db_path=db)
    rbac_store.assign_role(ALICE, "admin", "test", db_path=db)
    assert rbac_store.revoke_role(BOSS, "admin", db_path=db)


@pytest.mark.parametrize("method", ["PUT", "PATCH"])
def test_a_member_added_while_the_body_arrives_loses_the_role_with_the_membership(
    client: TestClient, db: Path, method: str
) -> None:
    user = _create(client)
    group = _group(client, "Engineering")
    empty: dict[str, Any] = {"schemas": [GROUP_URN], "displayName": "Engineering", "members": []}
    if method == "PATCH":
        empty = {"schemas": [PATCH_URN], "Operations": [{"op": "remove", "path": "members"}]}
    add = {"op": "add", "path": "members", "value": [{"value": user}]}
    url = f"/scim/v2/Groups/{group}"

    assert _answer_with_a_late_body(
        client, method, url, empty, {"schemas": [PATCH_URN], "Operations": [add]}
    ) == 200

    assert client.get(url).json()["members"] == []
    assert rbac_store.get_roles(ALICE, db_path=db) == []


def _create_inactive(client: TestClient, name: str) -> Any:
    body = {"schemas": [USER_URN], "userName": name, "active": False}
    return client.post("/scim/v2/Users", json=body)


def test_creating_the_last_admin_as_inactive_is_refused(client: TestClient, db: Path) -> None:
    rbac_store.assign_role(BOSS, "admin", "test", db_path=db)
    rbac_store.assign_role(BOSS, "writer", "test", db_path=db)

    answer = _create_inactive(client, BOSS)

    assert (answer.status_code, answer.json()["scimType"]) == (409, "mutability"), answer.text
    assert client.get("/scim/v2/Users").json()["totalResults"] == 0
    assert rbac_store.get_roles(BOSS, db_path=db) == ["admin", "writer"]
    assert not scim_store.is_deprovisioned(BOSS, db_path=db)
    assert scim_store.list_audit_events(subject=BOSS, db_path=db) == []


def test_a_user_created_inactive_holds_no_role(client: TestClient, db: Path) -> None:
    rbac_store.assign_role(BOSS, "admin", "test", db_path=db)
    rbac_store.assign_role(ALICE, "admin", "test", db_path=db)
    org = workspace_store.create_org("acme", "Acme", "test", db_path=db)
    workspace_store.add_membership(ALICE, "org", org["id"], "reader", "test", db_path=db)

    assert _create_inactive(client, ALICE).status_code == 201

    assert rbac_store.get_roles(ALICE, db_path=db) == []
    assert workspace_store.list_memberships(principal=ALICE, db_path=db) == []
    event = scim_store.list_audit_events(subject=ALICE, db_path=db)[-1]
    assert (event["operation"], event["roles_before"], event["roles_after"]) == (
        "user.create", ["admin"], [],
    )


def test_a_refused_duplicate_revokes_nothing(client: TestClient, db: Path) -> None:
    _create(client)
    rbac_store.assign_role(ALICE, "writer", "test", db_path=db)

    answer = _create_inactive(client, ALICE)

    assert (answer.status_code, answer.json()["scimType"]) == (409, "uniqueness"), answer.text
    assert rbac_store.get_roles(ALICE, db_path=db) == ["writer"]


def test_a_user_created_active_keeps_the_roles(client: TestClient, db: Path) -> None:
    rbac_store.assign_role(ALICE, "admin", "test", db_path=db)
    _create(client)
    assert rbac_store.get_roles(ALICE, db_path=db) == ["admin"]
