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

"""Malformed SCIM bodies are a SCIM 400, and none of them damages what is stored.

A user with a lone surrogate in an email was stored, its answer could not be encoded, and
neither could any later list of users.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ScimConfig, ServerConfig  # noqa: E402

TOKEN = "scim-" + "token-for-tests-0123456789"
USER = {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"], "userName": "ann"}
GROUP = {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:Group"], "displayName": "staff"}
PATCH = ["urn:ietf:params:scim:api:messages:2.0:PatchOp"]


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    config = ServerConfig(scim=ScimConfig(enabled=True), db_path=str(tmp_path / "registry.db"))
    config.scim_token = TOKEN
    return TestClient(
        create_app(config),
        raise_server_exceptions=False,
        headers={"Authorization": f"Bearer {TOKEN}"},
    )


def _refused(client: TestClient, method: str, path: str, body: Any) -> None:
    # ``json.dumps`` spells a lone surrogate as an escape, as a client would.
    answer = client.request(method, path, content=json.dumps(body))
    assert answer.status_code == 400, answer.text
    assert answer.headers["content-type"] == "application/scim+json"
    assert answer.json()["status"] == "400"


@pytest.mark.parametrize(
    "extra",
    [{"emails": [{"value": "\ud800"}]}, {"displayName": "\ud800"}, {"userName": "\ud800"}],
    ids=["email", "display-name", "user-name"],
)
def test_text_no_answer_can_hold_is_not_stored(client: TestClient, extra: Any) -> None:
    _refused(client, "POST", "/scim/v2/Users", {**USER, **extra})
    listed = client.get("/scim/v2/Users")
    assert (listed.status_code, listed.json()["totalResults"]) == (200, 0)


def test_text_outside_ascii_is_stored(client: TestClient) -> None:
    created = client.post("/scim/v2/Users", json={**USER, "displayName": "Zoë 😀"})
    assert (created.status_code, created.json()["displayName"]) == (201, "Zoë 😀")


@pytest.mark.parametrize(
    "body",
    [
        {"schemas": 5, "Operations": [{"op": "add", "path": "members", "value": []}]},
        {"schemas": PATCH, "Operations": [{"op": "add", "path": "members", "value": 5}]},
        {"schemas": PATCH, "Operations": [{"op": "remove", "path": 'members[value eq "\ud800"]'}]},
    ],
    ids=["schemas", "members", "surrogate"],
)
def test_a_malformed_group_change_is_refused(client: TestClient, body: Any) -> None:
    group = client.post("/scim/v2/Groups", json=GROUP).json()
    _refused(client, "PATCH", f"/scim/v2/Groups/{group['id']}", body)
    assert client.get(f"/scim/v2/Groups/{group['id']}").json() == group


def test_a_user_change_whose_path_is_not_text_is_refused(client: TestClient) -> None:
    user = client.post("/scim/v2/Users", json=USER).json()
    body = {"schemas": PATCH, "Operations": [{"op": "replace", "path": ["active"], "value": True}]}
    _refused(client, "PATCH", f"/scim/v2/Users/{user['id']}", body)
    assert client.get(f"/scim/v2/Users/{user['id']}").json() == user


def test_a_damaged_row_does_not_break_the_list(
    client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Earlier versions stored such an email; the row is answered and named in the log."""
    whole = [{"value": "sound-\U0001f600@example.org"}]
    sound = client.post("/scim/v2/Users", json={**USER, "userName": "bob", "emails": whole}).json()
    damaged = client.post("/scim/v2/Users", json=USER).json()["id"]
    stored = json.dumps([{"value": "ann\ud83d@example.org", "primary": True}])
    connection = sqlite3.connect(tmp_path / "registry.db")
    with connection:
        connection.execute("UPDATE scim_users SET emails = ? WHERE id = ?", (stored, damaged))

    listed = client.get("/scim/v2/Users")
    assert listed.status_code == 200
    emails = {user["id"]: user["emails"][0]["value"] for user in listed.json()["Resources"]}
    assert emails == {sound["id"]: whole[0]["value"], damaged: "ann\ufffd@example.org"}
    assert client.get(f"/scim/v2/Users/{damaged}").status_code == 200

    warned = [r.getMessage() for r in caplog.records if r.name == "novafabric.server.scim_store"]
    assert len(warned) == 2  # the list and the single read, and never for the sound row
    assert all(damaged in line and "example.org" not in line for line in warned)
    # Reading changes nothing in the store.
    assert connection.execute(
        "SELECT emails FROM scim_users WHERE id = ?", (damaged,)
    ).fetchone() == (stored,)
    connection.close()
