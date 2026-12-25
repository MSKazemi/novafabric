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

"""Blank names of SCIM users and groups, organizations and workspaces.

A new one is refused. One that an earlier version stored can still be read, changed and
removed, and a name whose stored bytes are not UTF-8 does not fail the list it is in.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import api_keys, rbac_store, scim_store, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ScimConfig, ServerConfig  # noqa: E402

TOKEN = "names-" + "token-for-tests-0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
USER_URN = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_URN = "urn:ietf:params:scim:schemas:core:2.0:Group"
BLANK = ["   ", "\t\n", "\u00a0"]
#: Bytes that are not UTF-8, stored as text. No route writes them.
NOT_UTF8 = "CAST(x'61EDA080' AS TEXT)"
SHOWN = r"a\xed\xa0\x80"


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture()
def client(db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    config = ServerConfig(
        scim=ScimConfig(enabled=True, group_role_map={"   ": "writer"}),
        db_path=str(db),
        local_token=TOKEN,
        i_accept_shared_capsule_store=True,
    )
    config.scim_token = TOKEN
    return TestClient(create_app(config), raise_server_exceptions=False, headers=AUTH)


def _user(name: str, **attributes: Any) -> dict[str, Any]:
    return {"schemas": [USER_URN], "userName": name, **attributes}


def _group(name: str, *members: str) -> dict[str, Any]:
    entries = [{"value": member} for member in members]
    return {"schemas": [GROUP_URN], "displayName": name, "members": entries}


def _refused(answer: Any, field: str) -> None:
    assert answer.status_code == 400, answer.text
    assert answer.headers["content-type"] == "application/scim+json"
    assert answer.json()["scimType"] == "invalidValue"
    assert field in answer.json()["detail"]


def _run(db: Path, sql: str) -> None:
    conn = sqlite3.connect(db)
    with conn:
        conn.execute(sql)
    conn.close()


# ── new names ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", BLANK, ids=repr)
def test_a_new_blank_scim_name_is_refused(client: TestClient, db: Path, name: str) -> None:
    _refused(client.post("/scim/v2/Users", json=_user(name)), "userName")
    _refused(client.post("/scim/v2/Groups", json=_group(name)), "displayName")
    assert scim_store.list_users(db_path=db)[0] == 0
    assert scim_store.list_groups(db_path=db)[0] == 0


@pytest.mark.parametrize("name", [" bob", "bob ", "bob\u00a0"], ids=repr)
def test_a_user_name_with_spaces_around_it_is_no_second_account(
    client: TestClient, db: Path, name: str
) -> None:
    assert client.post("/scim/v2/Users", json=_user("bob")).status_code == 201

    _refused(client.post("/scim/v2/Users", json=_user(name)), "userName")

    assert [user.user_name for user in scim_store.list_users(db_path=db)[1]] == ["bob"]


def test_spaces_inside_a_name_are_kept(client: TestClient) -> None:
    user = client.post("/scim/v2/Users", json=_user("Bob van Dyk"))
    group = client.post("/scim/v2/Groups", json=_group("Data Science "))
    assert (user.status_code, user.json()["userName"]) == (201, "Bob van Dyk")
    # A group is mapped to a role by its exact name, so it is stored as it was sent.
    assert (group.status_code, group.json()["displayName"]) == (201, "Data Science ")


@pytest.mark.parametrize("name", BLANK, ids=repr)
def test_a_new_blank_organization_or_workspace_is_refused(
    client: TestClient, db: Path, name: str
) -> None:
    org, _ = workspace_store.ensure_default(db_path=db)
    for path, body in (
        ("/v0/orgs", {"slug": "acme", "name": name}),
        ("/v0/workspaces", {"org_id": org, "slug": "team", "name": name}),
    ):
        answer = client.post(path, json=body)
        assert answer.status_code == 422, (path, answer.text)
        assert answer.json()["detail"][0]["loc"] == ["body", "name"]
    assert len(workspace_store.list_orgs(db_path=db)) == 1
    assert len(workspace_store.list_workspaces(db_path=db)) == 1


def test_a_group_cannot_be_renamed_to_a_blank_name(client: TestClient, db: Path) -> None:
    group = client.post("/scim/v2/Groups", json=_group("Data")).json()["id"]

    _refused(client.put(f"/scim/v2/Groups/{group}", json=_group("  ")), "displayName")

    stored = scim_store.get_group(group, db_path=db)
    assert stored is not None and stored.display_name == "Data"


# ── names an earlier version stored ─────────────────────────────────────────


def test_a_stored_blank_user_can_be_read_changed_and_deleted(client: TestClient, db: Path) -> None:
    user = scim_store.create_user("   ", db_path=db).id
    path = f"/scim/v2/Users/{user}"
    assert client.get(path).json()["userName"] == "   "
    assert client.get("/scim/v2/Users").json()["totalResults"] == 1
    # The identity provider is told that it exists, and links to it, as before.
    assert client.post("/scim/v2/Users", json=_user("   ")).status_code == 409

    rbac_store.assign_role("   ", "writer", "test", db_path=db)
    put = client.put(path, json=_user("   ", active=False))
    assert (put.status_code, put.json()["active"]) == (200, False), put.text
    assert rbac_store.get_roles("   ", db_path=db) == []

    assert client.delete(path).status_code == 204
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("name", ["   ", "bob "], ids=repr)
def test_a_deactivation_is_never_refused_for_its_name(
    client: TestClient, db: Path, name: str
) -> None:
    user = client.post("/scim/v2/Users", json=_user("bob")).json()["id"]

    answer = client.put(f"/scim/v2/Users/{user}", json=_user(name, active=False))

    assert (answer.status_code, answer.json()["active"]) == (200, False), answer.text
    assert scim_store.is_deprovisioned("bob", db_path=db)


def test_a_member_can_leave_a_stored_blank_group(client: TestClient, db: Path) -> None:
    """Refusing its name here would leave the role with a person who was removed."""
    bob = client.post("/scim/v2/Users", json=_user("bob")).json()["id"]
    group = scim_store.create_group("   ", db_path=db).id
    path = f"/scim/v2/Groups/{group}"
    assert client.put(path, json=_group("   ", bob)).status_code == 200
    assert rbac_store.get_roles("bob", db_path=db) == ["writer"]

    assert client.put(path, json=_group("   ")).status_code == 200

    assert rbac_store.get_roles("bob", db_path=db) == []
    assert client.get("/scim/v2/Groups").json()["totalResults"] == 1
    assert client.delete(path).status_code == 204


def test_a_stored_blank_organization_and_workspace_can_be_read_and_deleted(
    client: TestClient, db: Path
) -> None:
    org = workspace_store.create_org("acme", "   ", "test", db_path=db)["id"]
    ws = workspace_store.create_workspace(org, "team", "   ", "test", db_path=db)["id"]
    assert client.get(f"/v0/orgs/{org}").json()["org"]["name"] == "   "
    assert client.get(f"/v0/workspaces/{ws}").json()["workspace"]["name"] == "   "
    assert client.delete(f"/v0/workspaces/{ws}").status_code == 200
    assert client.delete(f"/v0/orgs/{org}").status_code == 200


# ── text that UTF-8 cannot hold ─────────────────────────────────────────────


def _dashboard(db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    from novafabric.serve.app import create_app as create_dashboard

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dashboard.jsonl"))
    return TestClient(
        create_dashboard(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=db),
        raise_server_exceptions=False,
        headers={**AUTH, "host": "127.0.0.1:4321"},
    )


def test_the_dashboard_refuses_a_subject_with_a_lone_surrogate(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dashboard = _dashboard(db, tmp_path, monkeypatch)

    answer = dashboard.post("/api/admin/roles", content=rb'{"subject": "\ud800", "role": "reader"}',
                            headers={"content-type": "application/json"})

    assert answer.status_code == 422, answer.text
    assert answer.json()["detail"][0]["loc"] == ["body", "subject"]
    assert dashboard.get("/api/admin/roles").json()["roles"] == []


def test_the_dashboard_lists_a_stored_subject_that_is_not_utf8(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.registry.store import get_db_path

    dashboard = _dashboard(db, tmp_path, monkeypatch)
    rbac_store.assign_role("alice", "reader", "test")
    _run(get_db_path(), f"INSERT INTO role_assignments VALUES ({NOT_UTF8}, 'reader', 't', 'now')")

    answer = dashboard.get("/api/admin/roles")

    assert answer.status_code == 200, answer.text
    assert {row["subject"] for row in answer.json()["roles"]} == {"alice", SHOWN}


def test_a_stored_name_that_is_not_utf8_does_not_fail_its_list(
    client: TestClient, db: Path
) -> None:
    org, ws = workspace_store.ensure_default(db_path=db)
    user = scim_store.create_user("bob", db_path=db).id
    group = scim_store.create_group("Data", db_path=db).id
    rbac_store.assign_role("alice", "reader", "test", db_path=db)
    workspace_store.add_membership("alice", "workspace", ws, "reader", "test", db_path=db)
    for sql in (
        f"UPDATE organizations SET name = {NOT_UTF8} WHERE id = '{org}'",
        f"UPDATE workspaces SET name = {NOT_UTF8} WHERE id = '{ws}'",
        f"UPDATE memberships SET principal = {NOT_UTF8}",
        f"UPDATE role_assignments SET subject = {NOT_UTF8}",
        f"UPDATE scim_users SET user_name = {NOT_UTF8} WHERE id = '{user}'",
        f"UPDATE scim_groups SET display_name = {NOT_UTF8} WHERE id = '{group}'",
    ):
        _run(db, sql)

    def got(path: str) -> Any:
        answer = client.get(path)
        assert answer.status_code == 200, (path, answer.text)
        return answer.json()

    assert got("/v0/orgs")["orgs"][0]["name"] == SHOWN
    assert got(f"/v0/orgs/{org}")["org"]["name"] == SHOWN
    assert got("/v0/workspaces")["workspaces"][0]["name"] == SHOWN
    assert got(f"/v0/workspaces/{ws}")["workspace"]["name"] == SHOWN
    assert got(f"/v0/workspaces/{ws}")["memberships"][0]["principal"] == SHOWN
    assert got("/v0/admin/roles")["roles"][0]["subject"] == SHOWN
    assert got("/scim/v2/Users")["Resources"][0]["userName"] == SHOWN
    assert got("/scim/v2/Groups")["Resources"][0]["displayName"] == SHOWN


def test_the_last_admin_guard_does_not_count_a_subject_it_cannot_read(
    client: TestClient, db: Path
) -> None:
    """The list shows such a row. The guard must not take it for another admin."""
    user = scim_store.create_user("bob", db_path=db).id
    group = scim_store.create_group("Admins", member_ids=[user], db_path=db).id
    scim_store.reconcile_subject_roles("bob", {"admin"}, "test", oidc_configured=False, db_path=db)
    _run(db, f"INSERT INTO role_assignments VALUES ({NOT_UTF8}, 'admin', 't', 'now')")

    answer = client.delete(f"/scim/v2/Groups/{group}")

    assert answer.status_code >= 400, answer.text
    assert rbac_store.get_roles("bob", db_path=db) == ["admin"]
    assert scim_store.get_group(group, db_path=db) is not None


# ── a name check never keeps access that is being taken away ────────────────


@pytest.mark.parametrize("name", ["   ", " bob", "bob "], ids=repr)
def test_an_inactive_create_under_a_refused_name_blocks_it_and_stores_no_user(
    client: TestClient, db: Path, name: str
) -> None:
    """Tokens and API keys can carry such a subject, so the refusal still takes access away."""
    assert client.post("/scim/v2/Users", json=_user("bob")).status_code == 201
    rbac_store.assign_role(name, "writer", "test", db_path=db)
    key, _ = api_keys.create_key(name, ["reader"], actor="test", db_path=db)
    bearer = {"Authorization": f"Bearer {key}"}
    assert client.get("/v0/assets", headers=bearer).status_code == 200

    answer = client.post("/scim/v2/Users", json=_user(name, active=False))

    _refused(answer, "userName")
    assert rbac_store.get_roles(name, db_path=db) == []
    assert client.get("/v0/assets", headers=bearer).status_code == 401
    assert [user.user_name for user in scim_store.list_users(db_path=db)[1]] == ["bob"]
    assert not scim_store.is_deprovisioned("bob", db_path=db)
    assert name in [e["subject"] for e in scim_store.list_audit_events(db_path=db)
                    if e["operation"] == "user.deactivate"]


def test_an_inactive_create_that_would_strand_the_last_admin_changes_nothing(
    client: TestClient, db: Path
) -> None:
    rbac_store.assign_role("boss ", "admin", "test", db_path=db)

    answer = client.post("/scim/v2/Users", json=_user("boss ", active=False))

    assert answer.status_code == 409, answer.text
    assert rbac_store.get_roles("boss ", db_path=db) == ["admin"]
    assert not scim_store.is_deprovisioned("boss ", db_path=db)


def test_a_put_with_a_blank_new_name_still_removes_a_member(
    client: TestClient, db: Path
) -> None:
    bob, eve = (
        client.post("/scim/v2/Users", json=_user(name)).json()["id"] for name in ("bob", "eve")
    )
    client.app.state.config.scim.group_role_map = {"Data": "writer"}  # type: ignore[attr-defined]
    group = client.post("/scim/v2/Groups", json=_group("Data", bob, eve)).json()["id"]
    assert rbac_store.get_roles("bob", db_path=db) == ["writer"]

    answer = client.put(f"/scim/v2/Groups/{group}", json=_group("  ", eve))

    assert answer.status_code == 200, answer.text
    assert answer.json()["displayName"] == "Data"
    assert answer.json()["members"] == [{"value": eve}]
    assert rbac_store.get_roles("bob", db_path=db) == []
    assert rbac_store.get_roles("eve", db_path=db) == ["writer"]


def test_a_put_with_a_blank_new_name_that_only_adds_a_member_is_refused(
    client: TestClient, db: Path
) -> None:
    bob = client.post("/scim/v2/Users", json=_user("bob")).json()["id"]
    group = client.post("/scim/v2/Groups", json=_group("Data")).json()["id"]

    _refused(client.put(f"/scim/v2/Groups/{group}", json=_group("  ", bob)), "displayName")

    stored = scim_store.get_group(group, db_path=db)
    assert stored is not None and stored.members == []


# ── a read that decides something stays strict ──────────────────────────────


def test_a_decision_is_not_made_on_a_name_that_cannot_be_read(
    client: TestClient, db: Path
) -> None:
    """The workspace of a bound key, a webhook and a quota are looked up in these lists."""
    from novafabric.server import webhooks
    from novafabric.server.auth import RegistryUnavailableError
    from novafabric.server.key_binding import _is_bound_workspace

    _, ws = workspace_store.ensure_default(db_path=db)
    assert _is_bound_workspace(ws, "default", db)
    _run(db, f"UPDATE workspaces SET name = {NOT_UTF8}")
    _run(db, f"UPDATE organizations SET name = {NOT_UTF8}")

    with pytest.raises(RegistryUnavailableError):
        _is_bound_workspace(ws, "default", db)
    with pytest.raises(sqlite3.OperationalError):
        webhooks._validate_workspace("default", db)
    with pytest.raises(sqlite3.OperationalError):
        workspace_store.list_orgs(db_path=db)
