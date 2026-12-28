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

"""Characters that a new name of a user, group, organization, workspace, role or key may hold.

A new name must show something and must not hold a character that hides or reorders text.
One stored by an earlier version can still be read, changed and removed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import api_keys, rbac_store, scim_store, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ScimConfig, ServerConfig  # noqa: E402

TOKEN = "chars-" + "token-for-tests-0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
USER_URN = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_URN = "urn:ietf:params:scim:schemas:core:2.0:Group"
PATCH_URN = "urn:ietf:params:scim:api:messages:2.0:PatchOp"

#: Nothing to see: spaces, joiners, fillers, a blank Braille cell, a lone accent.
NOTHING = ["", "   ", "\u200c", "\u200d\u200c", "\u2060", "\u00ad", "\u3164", "\u2800", "\u0301"]
BIDI = [chr(point) for point in (*range(0x202A, 0x202F), *range(0x2066, 0x206A))]
FORBIDDEN = [
    "a\x00b", "a\x07", "a\nb", "a\tb", "a\x7f", "a\x85b", "a\ud800",
    "bob\u200b", "\ufeffbob", *(f"bo{control}b" for control in BIDI),
]
#: Each looks like another name: invisible characters, a line or paragraph separator, a space
#: that is not the ASCII one, a joiner or a direction mark that no script there needs.
LOOKS_ALIKE = [
    "ali\u2060ce", "ali\u00adce", "ali\u034fce", "alice\U000e0041", "ali\u3164ce", "al\u200cice",
    "al\u200dice", "alice\u200e", "alice\u200f", "ali\u2028ce", "ali\u2029ce", "a\u00a0b",
    "a\u2003b", "a\u202fb", "a\u3000b", "alice\u00a0",
]
#: Persian with a ZWNJ, Arabic, Hindi with a ZWJ, emoji sequences, and ordinary names.
ORDINARY = [
    "bob", "Bob van Dyk", "O'Brien-Müller", "李", "علی", "می\u200cخواهم", "हिन्दी",
    "क्\u200dष", "\U0001f468\u200d\U0001f469\u200d\U0001f467", "❤\ufe0f team",
    "...", ".env", "a.b", "J.", ". .",
    "محمد رضا", "علی\u200cرضا", "مُحَمَّد", "प्रिया शर्मा", "\U0001f469\U0001f3fd\u200d\U0001f4bb ops",
    "\U0001f3f3\ufe0f\u200d\U0001f308", "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f",
]
#: One of each kind, for the routes. A browser takes "." and ".." out of a URL.
BAD = [
    ".", "..", "\u200c", "a\x00b", "bob\u200b", "bo\u202eb", "\ufeffbob", "ali\u2060ce", "a\u00a0b", "a\u2028b",
]


def make_client(db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    config = ServerConfig(
        scim=ScimConfig(enabled=True),
        db_path=str(db),
        local_token=TOKEN,
        i_accept_shared_capsule_store=True,
    )
    config.scim_token = TOKEN
    return TestClient(create_app(config), raise_server_exceptions=False, headers=AUTH)


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture()
def client(db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    return make_client(db, tmp_path, monkeypatch)


def _post(client: TestClient, path: str, body: dict[str, Any]) -> Any:
    # json.dumps escapes a lone surrogate, which the client's own encoder cannot write.
    return client.post(path, content=json.dumps(body), headers={"content-type": "application/json"})


def _user(name: str, **attributes: Any) -> dict[str, Any]:
    return {"schemas": [USER_URN], "userName": name, **attributes}


def _group(name: str, *members: str) -> dict[str, Any]:
    entries = [{"value": member} for member in members]
    return {"schemas": [GROUP_URN], "displayName": name, "members": entries}


def _requests(org: str, ws: str, name: str) -> list[tuple[str, dict[str, Any], str]]:
    """(path, body, the field that holds *name*) for every ``/v0`` route that stores one."""
    return [
        ("/v0/orgs", {"slug": "acme", "name": name}, "name"),
        ("/v0/workspaces", {"org_id": org, "slug": "team", "name": name}, "name"),
        (f"/v0/workspaces/{ws}/memberships", {"principal": name, "role": "reader"}, "principal"),
        ("/v0/admin/roles", {"subject": name, "role": "reader"}, "subject"),
        ("/v0/api-keys", {"owner": name}, "owner"),
    ]


# ── the rule ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", NOTHING + FORBIDDEN + LOOKS_ALIKE + [".", ".."], ids=ascii)
def test_a_name_that_hides_something_is_refused(name: str) -> None:
    from novafabric._names import name_problem

    assert name_problem(name)


@pytest.mark.parametrize("name", ORDINARY, ids=ascii)
def test_an_ordinary_name_is_accepted(name: str) -> None:
    from novafabric._names import name_problem

    assert name_problem(name) is None


# ── every route that stores a new name ──────────────────────────────────────


@pytest.mark.parametrize("name", BAD + ["a\ud800"], ids=ascii)
def test_scim_refuses_the_name(client: TestClient, db: Path, name: str) -> None:
    for path, body in (("/scim/v2/Users", _user(name)), ("/scim/v2/Groups", _group(name))):
        answer = _post(client, path, body)
        assert answer.status_code == 400, (path, answer.text)
        # A body that cannot be written as UTF-8 is refused before it is read.
        expected = "invalidSyntax" if "\ud800" in name else "invalidValue"
        assert answer.json()["scimType"] == expected
    assert scim_store.list_users(db_path=db)[0] == 0
    assert scim_store.list_groups(db_path=db)[0] == 0


@pytest.mark.parametrize("name", BAD + ["a\ud800"], ids=ascii)
def test_every_v0_route_refuses_the_name(client: TestClient, db: Path, name: str) -> None:
    org, ws = workspace_store.ensure_default(db_path=db)
    for path, body, field in _requests(org, ws, name):
        answer = _post(client, path, body)
        assert answer.status_code == 422, (path, answer.text)
        assert answer.json()["detail"][0]["loc"] == ["body", field], path
    assert len(workspace_store.list_orgs(db_path=db)) == 1
    assert len(workspace_store.list_workspaces(db_path=db)) == 1
    assert rbac_store.list_assignments(db_path=db) == []
    assert client.get("/v0/api-keys").json()["api_keys"] == []


@pytest.mark.parametrize("name", ["می\u200cخواهم", "क्\u200dष"], ids=ascii)
def test_every_route_accepts_an_ordinary_name_with_a_joiner(
    client: TestClient, db: Path, name: str
) -> None:
    org, ws = workspace_store.ensure_default(db_path=db)
    for path, body, _ in _requests(org, ws, name):
        answer = _post(client, path, body)
        assert answer.status_code in (200, 201), (path, answer.text)
    for path, body in (("/scim/v2/Users", _user(name)), ("/scim/v2/Groups", _group(name))):
        answer = _post(client, path, body)
        assert answer.status_code == 201, (path, answer.text)


def test_a_group_cannot_be_renamed_to_a_hidden_name(client: TestClient, db: Path) -> None:
    group = _post(client, "/scim/v2/Groups", _group("Data")).json()["id"]

    answer = client.put(f"/scim/v2/Groups/{group}", json=_group("Data\u200b"))

    assert answer.status_code == 400, answer.text
    assert [g.display_name for g in scim_store.list_groups(db_path=db)[1]] == ["Data"]


# ── the dashboard's role route ──────────────────────────────────────────────


def make_dashboard(db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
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


@pytest.mark.parametrize("name", BAD + ["a\ud800"], ids=ascii)
def test_the_dashboard_refuses_the_subject(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    dashboard = make_dashboard(db, tmp_path, monkeypatch)

    answer = _post(dashboard, "/api/admin/roles", {"subject": name, "role": "reader"})

    assert answer.status_code == 422, answer.text
    assert answer.json()["detail"][0]["loc"] == ["body", "subject"]
    assert dashboard.get("/api/admin/roles").json()["roles"] == []


# ── names stored by an earlier version ──────────────────────────────────────


@pytest.mark.parametrize(
    "name",
    ["a\x00b", "bo\u202eb", "bob\u200b", "ali\u2060ce", "a\u00a0b", "a\u2028b", ".", ".."],
    ids=ascii,
)
def test_a_stored_user_can_be_read_deactivated_and_deleted(
    client: TestClient, db: Path, name: str
) -> None:
    user = scim_store.create_user(
        name, active=True, external_id=None, display_name=None, emails=[], db_path=db
    )

    listed = client.get("/scim/v2/Users")
    off = client.patch(
        f"/scim/v2/Users/{user.id}",
        json={"schemas": [PATCH_URN],
              "Operations": [{"op": "replace", "path": "active", "value": False}]},
    )

    assert [u["userName"] for u in listed.json()["Resources"]] == [name]
    assert (off.status_code, off.json()["active"]) == (200, False)
    assert client.delete(f"/scim/v2/Users/{user.id}").status_code == 204


def test_an_inactive_create_under_a_hidden_name_blocks_it(client: TestClient, db: Path) -> None:
    answer = _post(client, "/scim/v2/Users", _user("bob\u200b", active=False))

    assert answer.status_code == 400, answer.text
    assert scim_store.is_deprovisioned("bob\u200b", db_path=db)
    assert scim_store.list_users(db_path=db)[0] == 0


def test_a_member_can_leave_a_stored_group(client: TestClient, db: Path) -> None:
    user = _post(client, "/scim/v2/Users", _user("bob")).json()["id"]
    group = scim_store.create_group(
        "Data\u200b", external_id=None, member_ids=[user], db_path=db
    )

    answer = client.put(f"/scim/v2/Groups/{group.id}", json=_group("Ops\u200b"))

    assert answer.status_code == 200, answer.text
    assert (answer.json()["displayName"], answer.json().get("members", [])) == ("Data\u200b", [])
    assert client.delete(f"/scim/v2/Groups/{group.id}").status_code == 204


@pytest.mark.parametrize("name", ["bo\u202eb", "ali\u2060ce", "a\u00a0b"], ids=ascii)
def test_stored_names_can_be_read_and_removed(client: TestClient, db: Path, name: str) -> None:
    org = workspace_store.create_org("acme", name, "test", db_path=db)
    default_org, ws = workspace_store.ensure_default(db_path=db)
    team = workspace_store.create_workspace(default_org, "team", name, "test", db_path=db)
    workspace_store.add_membership(name, "workspace", ws, "reader", "test", db_path=db)
    rbac_store.assign_role(name, "reader", "test", db_path=db)
    _, key = api_keys.create_key(name, ["reader"], actor="test", db_path=db)

    assert name in [row["name"] for row in client.get("/v0/orgs").json()["orgs"]]
    assert name in [row["subject"] for row in client.get("/v0/admin/roles").json()["roles"]]
    assert name in [row["owner"] for row in client.get("/v0/api-keys").json()["api_keys"]]
    for path in (
        f"/v0/orgs/{org['id']}",
        f"/v0/workspaces/{team['id']}",
        f"/v0/workspaces/{ws}/memberships/{quote(name)}/reader",
        f"/v0/admin/roles/{quote(name)}/reader",
        f"/v0/api-keys/{key['key_id']}",
    ):
        answer = client.delete(path)
        assert answer.status_code == 200, (path, answer.text)


def test_a_group_put_with_an_empty_name_still_removes_a_member(
    client: TestClient, db: Path
) -> None:
    user = _post(client, "/scim/v2/Users", _user("bob")).json()["id"]
    group = _post(client, "/scim/v2/Groups", _group("Data", user)).json()["id"]

    # Nobody is removed: the empty name is refused, as in a create.
    assert client.put(f"/scim/v2/Groups/{group}", json=_group("", user)).status_code == 400
    assert _post(client, "/scim/v2/Groups", _group("")).status_code == 400

    answer = client.put(f"/scim/v2/Groups/{group}", json=_group(""))

    assert answer.status_code == 200, answer.text
    assert (answer.json()["displayName"], answer.json().get("members", [])) == ("Data", [])


# ── a name with a "/", which is sent as %2F and decoded before the route is matched ──

#: The last one has a line break, which only an earlier version could store.
IN_A_PATH = [
    "team/alice", "https://idp.example/users/7", "/alice", "alice/", "a//b", "a/reader",
    "50%/50", "100%", "who?", "c#", "a b", "a?b#c/d e%", "a\n/b",
]


def _role_path(prefix: str, name: str) -> str:
    return f"{prefix}/{quote(name, safe='')}/reader"


@pytest.mark.parametrize("name", IN_A_PATH, ids=ascii)
def test_a_role_and_a_membership_of_the_name_can_be_removed(
    client: TestClient, db: Path, name: str
) -> None:
    _, ws = workspace_store.ensure_default(db_path=db)
    rbac_store.assign_role(name, "reader", "test", db_path=db)
    workspace_store.add_membership(name, "workspace", ws, "reader", "test", db_path=db)
    members = f"/v0/workspaces/{ws}/memberships"
    assert [r["subject"] for r in client.get("/v0/admin/roles").json()["roles"]] == [name]
    listed = client.get(f"/v0/workspaces/{ws}").json()["memberships"]
    assert [m["principal"] for m in listed] == [name]

    for path in (_role_path("/v0/admin/roles", name), _role_path(members, name)):
        answer = client.delete(path)
        assert answer.status_code == 200, (path, answer.text)

    assert rbac_store.list_assignments(db_path=db) == []
    assert client.get(f"/v0/workspaces/{ws}").json()["memberships"] == []


@pytest.mark.parametrize("name", IN_A_PATH, ids=ascii)
def test_the_dashboard_removes_a_role_of_the_name(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    dashboard = make_dashboard(db, tmp_path, monkeypatch)
    # The registry the dashboard was started on: its role routes read and write it.
    rbac_store.assign_role(name, "reader", "test", db_path=db)

    answer = dashboard.delete(_role_path("/api/admin/roles", name))

    assert answer.status_code == 200, answer.text
    assert answer.json()["subject"] == name
    assert dashboard.get("/api/admin/roles").json()["roles"] == []


# ── a trailing slash is not redirected ──
# The new URL would hold the decoded name, where "#" or "?" ends the path: another name's role.


@pytest.mark.parametrize("name", ["bob/reader#", "bob/reader?", "bob#", "bob"], ids=ascii)
@pytest.mark.parametrize("tail", ["/", "//", "%2F"])
def test_a_delete_with_a_trailing_slash_removes_nothing(
    client: TestClient, db: Path, name: str, tail: str
) -> None:
    _, ws = workspace_store.ensure_default(db_path=db)
    for subject in {"bob", name}:
        rbac_store.assign_role(subject, "reader", "test", db_path=db)
        workspace_store.add_membership(subject, "workspace", ws, "reader", "test", db_path=db)
    stored = len({"bob", name})

    for prefix in ("/v0/admin/roles", f"/v0/workspaces/{ws}/memberships"):
        path = _role_path(prefix, name) + tail
        answer = client.delete(path, follow_redirects=False)
        assert answer.status_code == 404, (path, answer.status_code, answer.headers)

    assert len(rbac_store.list_assignments(db_path=db)) == stored
    assert len(client.get(f"/v0/workspaces/{ws}").json()["memberships"]) == stored


@pytest.mark.parametrize("name", ["bob/reader#", "bob/reader?", "bob"], ids=ascii)
@pytest.mark.parametrize("tail", ["/", "//", "%2F"])
def test_the_dashboard_delete_with_a_trailing_slash_removes_nothing(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, tail: str
) -> None:
    dashboard = make_dashboard(db, tmp_path, monkeypatch)
    for subject in {"bob", name}:
        rbac_store.assign_role(subject, "reader", "test")

    path = _role_path("/api/admin/roles", name) + tail
    answer = dashboard.delete(path, follow_redirects=False)

    assert answer.status_code == 404, (path, answer.status_code, answer.headers)
    assert len(rbac_store.list_assignments()) == len({"bob", name})


def test_the_record_of_a_removal_encodes_the_principal(
    client: TestClient, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import audit

    lines: list[str] = []
    append = audit.append

    def record(**entry: Any) -> Any:
        lines.append(entry["cli_equivalent"])
        return append(**entry)

    monkeypatch.setattr(audit, "append", record)
    _, ws = workspace_store.ensure_default(db_path=db)
    workspace_store.add_membership("a/b c#", "workspace", ws, "reader", "test", db_path=db)
    path = _role_path(f"/v0/workspaces/{ws}/memberships", "a/b c#")

    assert client.delete(path).status_code == 200
    assert lines == [f"DELETE /v0/workspaces/{ws}/memberships/a%2Fb%20c%23/reader"]
