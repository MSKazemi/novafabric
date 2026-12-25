"""A stored record that cannot be read is refused by the ``nova server`` routes, not a 500.

The answer is a fixed text with an error reference, in the shape ``api/openapi.yaml`` documents:
it never repeats what is stored. The server log names the record.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from .test_openapi_matches_server import (  # noqa: E402
    RUN_ID,
    Api,
    _enable_scim,
    _store_capsule,
    home,  # noqa: F401 -- a fixture
)

MARKER = "stored-text-7731"
NOT_JSON = f"{{{MARKER}"
NOT_TEXT = MARKER.encode() + b"\xff"  # sqlite3 itself raises for text that is not UTF-8
REFUSED = r"^{} cannot be read \(details in the server log, error ref [0-9a-f]{{12}}\)$"

ASSET_YAML = """
novafabric_spec_version: "0.1"
asset_type: model
name: stored-model
version: "1.0.0"
status: development
spec:
  framework: pytorch
  artifact_path: /tmp/model.pt
"""

#: What a seed returns: the database, the table with its key column, the key of the row, and the
#: GET requests that read the row.
Seeded = tuple[Path, str, str, str, list[tuple[str, dict[str, str]]]]


def _api_key(api: Api) -> Seeded:
    keys = api.call("GET", "/v0/api-keys", 200).json()["api_keys"]
    other = next(key["key_id"] for key in keys if key["owner"] == "reader@example.test")
    return api.db_path, "api_keys", "key_id", other, [("/v0/api-keys", {})]


def _asset(api: Api) -> Seeded:
    asset = api.call("POST", "/v0/assets", 201, json={"spec_yaml": ASSET_YAML}).json()["id"]
    return api.db_path, "assets", "id", asset, [("/v0/assets/{asset_id}", {"asset_id": asset})]


def _listed_asset(api: Api) -> Seeded:
    return (*_asset(api)[:4], [("/v0/assets", {})])


def _capsule(api: Api) -> Seeded:
    _store_capsule(api.runs)
    return api.db_path, "runs_cache", "run_id", RUN_ID, [("/v0/capsules", {})]


def _webhook(api: Api) -> Seeded:
    body = {"url": "https://93.184.216.34/hook", "event_types": ["capsule.created"]}
    hook = api.call("POST", "/v0/webhooks", 201, json=body).json()["webhook"]["hook_id"]
    one = {"hook_id": hook}
    reads = [
        ("/v0/webhooks", {}),
        ("/v0/webhooks/{hook_id}", one),
        ("/v0/webhooks/{hook_id}/deliveries", one),
    ]
    return api.db_path, "webhooks", "hook_id", hook, reads


def _scim_user(api: Api) -> Seeded:
    _enable_scim(api)
    body = {
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
        "userName": "ann",
        "emails": [{"value": "ann@example.test", "primary": True}],
    }
    user = api.call("POST", "/scim/v2/Users", 201, caller="scim", json=body).json()["id"]
    reads = [("/scim/v2/Users", {}), ("/scim/v2/Users/{user_id}", {"user_id": user})]
    return api.db_path, "scim_users", "id", user, reads


def _replay(api: Api) -> Seeded:
    from novafabric.jobs.store import default_jobs_db_path

    _store_capsule(api.runs)
    body = {"run_id": RUN_ID, "mode": "forensic"}
    replay = api.call("POST", "/v0/replays", 202, json=body).json()["replay_id"]
    one = {"replay_id": replay}
    reads = [("/v0/replays/{replay_id}", one), ("/v0/replays/{replay_id}/events", one)]
    return default_jobs_db_path(), "jobs", "job_id", replay, reads


def _policy(api: Api) -> Seeded:
    from novafabric.promote.policy_store import PolicyStore
    from novafabric.server.routes.seal import _merkle_db_path

    policies = PolicyStore(_merkle_db_path())
    policies.put(json.dumps({"rules": []}))
    policies.close()
    return _merkle_db_path(), "promote_policy", "id", "1", [("/v0/seal/policy", {})]


def _damage(seeded: Seeded, column: str, stored: str | bytes) -> None:
    db_path, table, key_column, key, _reads = seeded
    connection = sqlite3.connect(db_path)
    changed = connection.execute(
        f"UPDATE {table} SET {column} = CAST(? AS TEXT) WHERE {key_column} = ?", (stored, key)
    ).rowcount
    connection.commit()
    connection.close()
    assert changed == 1


CASES: list[tuple[Callable[[Api], Seeded], str, str | bytes, str]] = [
    (_api_key, "roles", NOT_JSON, "a stored API key"),
    (_api_key, "roles", f'{{"{MARKER}": 1}}', "a stored API key"),
    (_api_key, "roles", '["reader", 5]', "a stored API key"),
    (_api_key, "expires_at", MARKER, "a stored API key"),
    (_api_key, "expires_at", NOT_TEXT, "a stored API key"),
    (_api_key, "owner", NOT_TEXT, "a stored API key"),
    (_asset, "status", NOT_TEXT, "a stored asset"),
    (_asset, "spec_json", NOT_TEXT, "a stored asset"),
    (_listed_asset, "status", NOT_TEXT, "a stored asset"),
    (_capsule, "command_json", NOT_JSON, "a run in the runs index"),
    (_webhook, "event_types", NOT_JSON, "a stored webhook"),
    (_webhook, "event_types", f'"{MARKER}"', "a stored webhook"),
    (_scim_user, "emails", NOT_JSON, "a stored user"),
    (_scim_user, "emails", f'{{"{MARKER}": 1}}', "a stored user"),
    (_replay, "payload", NOT_JSON, "the stored replay job"),
    (_replay, "state", MARKER, "the stored replay job"),
    (_policy, "version", MARKER, "the stored promotion policy"),
]


def _text(answer: Any) -> str:
    body = answer.json()
    return body["error"]["message"] if "error" in body else body["detail"]


@pytest.mark.parametrize(
    ("seed", "column", "stored", "what"),
    CASES,
    ids=[f"{seed.__name__[1:]}-{column}-{i}" for i, (seed, column, _, _) in enumerate(CASES)],
)
def test_a_malformed_record_is_refused_with_a_fixed_text(
    home: Path,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
    seed: Callable[[Api], Seeded],
    column: str,
    stored: str | bytes,
    what: str,
) -> None:
    api = Api(home)
    seeded = seed(api)
    key, reads = seeded[3], seeded[4]
    caller = "scim" if seed is _scim_user else "admin"
    for template, names in reads:
        api.call("GET", template, 200, caller=caller, **names)

    _damage(seeded, column, stored)

    for template, names in reads:
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            answer = api.call("GET", template, 422, caller=caller, **names)
        api.check()
        assert re.match(REFUSED.format(what), _text(answer)), answer.text
        assert MARKER not in answer.text
        reference = _text(answer).rpartition(" ")[2].rstrip(")")
        logged = [r.getMessage() for r in caplog.records if reference in r.getMessage()]
        assert len(logged) == 1
        if seed not in (_policy, _listed_asset):
            assert key in logged[0], "the log does not say which record"


DAMAGED_LISTS = [NOT_JSON, f'{{"{MARKER}": 1}}', f'"{MARKER}"', "null"]


@pytest.mark.parametrize("stored", [*DAMAGED_LISTS, "[5]", '["reader", null]', NOT_TEXT])
def test_a_damaged_api_key_does_not_block_the_others_or_its_own_revocation(
    home: Path,  # noqa: F811
    stored: str | bytes,
) -> None:
    from novafabric.server import api_keys

    api = Api(home)
    seeded = _api_key(api)
    damaged = seeded[3]
    listed = api_keys.list_keys(db_path=api.db_path)
    ids = {key["owner"].partition("@")[0]: key["key_id"] for key in listed}
    _damage(seeded, "roles", stored)

    api.call("POST", "/v0/api-keys/{key_id}/rotate", 201, key_id=ids["writer"])
    api.call("DELETE", "/v0/api-keys/{key_id}", 200, key_id=ids["auditor"])
    assert api_keys.verify_key(api.keys["auditor"], db_path=api.db_path) is None

    count = api_keys.count_keys(db_path=api.db_path)
    answer = api.call("POST", "/v0/api-keys/{key_id}/rotate", 422, key_id=damaged)
    assert re.match(REFUSED.format("a stored API key"), _text(answer)), answer.text
    assert api_keys.count_keys(db_path=api.db_path) == count, "a refused rotation made a key"

    api.call("DELETE", "/v0/api-keys/{key_id}", 200, key_id=damaged)
    api.call("DELETE", "/v0/api-keys/{key_id}", 404, key_id="none-such")
    api.check()
    assert api_keys.verify_key(api.keys["reader"], db_path=api.db_path) is None
    row = sqlite3.connect(api.db_path).execute(
        "SELECT revoked_at, rotated_to FROM api_keys WHERE key_id = ?", (damaged,)
    ).fetchone()
    assert row[0] is not None and row[1] is None


def test_a_key_with_a_damaged_expiry_is_not_copied_by_a_rotation(home: Path) -> None:  # noqa: F811
    api = Api(home)
    seeded = _api_key(api)
    _damage(seeded, "expires_at", MARKER)
    answer = api.call("POST", "/v0/api-keys/{key_id}/rotate", 422, key_id=seeded[3])
    api.check()
    assert MARKER not in answer.text


def _signs_in(api: Api, status: int) -> None:
    api.call("GET", "/v0/assets", status, caller="reader")
    api.check()


def test_a_key_with_a_damaged_digest_matches_nothing(home: Path) -> None:  # noqa: F811
    api = Api(home)
    _damage(_api_key(api), "secret_sha256", "d\u00e9j\u00e0")
    _signs_in(api, 401)


@pytest.mark.parametrize(
    ("column", "status"),
    [("expires_at", 401), ("roles", 401), ("owner", 401), ("secret_sha256", 401),
     ("last_used_at", 200)],
)
def test_a_key_with_a_field_that_is_not_text_is_not_a_store_outage(
    home: Path, column: str, status: int  # noqa: F811
) -> None:
    """It was a 503 that said to retry shortly, which can never help."""
    api = Api(home)
    _damage(_api_key(api), column, NOT_TEXT)
    _signs_in(api, status)


@pytest.mark.parametrize("stored", [MARKER, NOT_TEXT])
def test_an_asset_with_a_damaged_status_is_not_promoted(
    home: Path, stored: str | bytes  # noqa: F811
) -> None:
    api = Api(home)
    seeded = _asset(api)
    asset = seeded[3]
    _damage(seeded, "status", stored)
    answer = api.call(
        "PUT", "/v0/assets/{asset_id}/promote", 422, asset_id=asset, json={"to_status": "staging"}
    )
    api.check()
    assert re.match(REFUSED.format("a stored asset"), _text(answer)), answer.text
    assert MARKER not in answer.text


@pytest.mark.parametrize("stored", [NOT_JSON, NOT_TEXT])
def test_an_asset_with_a_damaged_spec_is_archived(
    home: Path, stored: str | bytes  # noqa: F811
) -> None:
    api = Api(home)
    seeded = _asset(api)
    _damage(seeded, "status", "production")
    _damage(seeded, "spec_json", stored)
    one, body = {"asset_id": seeded[3]}, {"to_status": "archived"}
    answer = api.call("PUT", "/v0/assets/{asset_id}/promote", 200, json=body, **one)
    api.check()
    assert answer.json()["status"] == "archived"


def test_a_list_of_assets_with_an_old_cursor_is_refused_too(home: Path) -> None:  # noqa: F811
    from novafabric.server.pagination import encode_cursor

    api = Api(home)
    _damage(_asset(api), "status", NOT_TEXT)
    answer = api.call("GET", "/v0/assets", 422, params={"cursor": encode_cursor(0)})
    api.check()
    assert re.match(REFUSED.format("a stored asset"), _text(answer)), answer.text


def test_a_refused_change_of_a_damaged_webhook_stores_nothing(home: Path) -> None:  # noqa: F811
    api = Api(home)
    seeded = _webhook(api)
    one = {"hook_id": seeded[3]}
    _damage(seeded, "event_types", NOT_JSON)

    api.call("PATCH", "/v0/webhooks/{hook_id}", 422, json={"disabled": True}, **one)
    row = sqlite3.connect(api.db_path).execute("SELECT disabled FROM webhooks").fetchone()
    assert row == (0,), "the refused change was stored"
    body = {"disabled": True, "event_types": ["capsule.created"]}
    hook = api.call("PATCH", "/v0/webhooks/{hook_id}", 200, json=body, **one).json()["webhook"]
    assert hook["disabled"] is True and hook["event_types"] == ["capsule.created"]
    api.call("PATCH", "/v0/webhooks/{hook_id}", 404, json={"disabled": True})
    api.check()


def _patch(path: str, value: Any) -> dict[str, Any]:
    return {
        "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
        "Operations": [{"op": "replace", "path": path, "value": value}],
    }


@pytest.mark.parametrize("stored", DAMAGED_LISTS)
def test_a_damaged_user_can_be_deactivated_and_deleted(
    home: Path,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
    stored: str,
) -> None:
    from novafabric.server import rbac_store, scim_store

    api = Api(home)
    seeded = _scim_user(api)
    one = {"caller": "scim", "user_id": seeded[3]}
    for subject, role in (("ann", "writer"), ("bob", "admin")):
        rbac_store.assign_role(subject, role, assigned_by="test", db_path=api.db_path)
    _damage(seeded, "emails", stored)

    with caplog.at_level(logging.WARNING):
        answer = api.call(
            "PATCH", "/scim/v2/Users/{user_id}", 200, json=_patch("active", False), **one
        )
    assert answer.json()["active"] is False
    assert "emails" not in answer.json()
    assert [m for m in caplog.messages if seeded[3] in m], "the log does not say which user"
    assert MARKER not in caplog.text + answer.text
    assert scim_store.is_deprovisioned("ann", db_path=api.db_path)
    assert not rbac_store.get_roles("ann", db_path=api.db_path)

    api.call("GET", "/scim/v2/Users/{user_id}", 422, **one)
    whole = {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"], "userName": "ann"}
    api.call("PUT", "/scim/v2/Users/{user_id}", 200, json=whole, **one)  # writes new e-mails
    api.call("GET", "/scim/v2/Users/{user_id}", 200, **one)
    api.call("DELETE", "/scim/v2/Users/{user_id}", 204, **one)
    api.call("GET", "/scim/v2/Users/{user_id}", 404, **one)
    api.check()
    assert scim_store.is_deprovisioned("ann", db_path=api.db_path)


def test_a_damaged_user_does_not_block_a_group_change_for_the_others(
    home: Path,  # noqa: F811
) -> None:
    from novafabric.server import rbac_store

    api = Api(home)
    api.app.state.config.scim.group_role_map = {"staff": "writer"}
    seeded = _scim_user(api)
    ids = [seeded[3]]
    for name in ("bea", "cat"):
        body = {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"], "userName": name}
        ids.append(api.call("POST", "/scim/v2/Users", 201, caller="scim", json=body).json()["id"])
    staff = {
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:Group"],
        "displayName": "staff",
        "members": [{"value": user_id} for user_id in ids],
    }
    group = api.call("POST", "/scim/v2/Groups", 201, caller="scim", json=staff).json()["id"]

    def roles() -> list[set[str]]:
        names = ("ann", "bea", "cat")
        return [set(rbac_store.get_roles(name, db_path=api.db_path)) for name in names]

    assert roles() == [{"writer"}] * 3
    _damage(seeded, "emails", NOT_JSON)
    api.call("DELETE", "/scim/v2/Groups/{group_id}", 204, caller="scim", group_id=group)
    api.check()
    assert roles() == [set()] * 3


def test_a_replay_job_damaged_while_its_events_are_read_ends_the_stream(
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from novafabric.server.routes import replays

    api = Api(home)
    _db_path, _table, _key_column, key, _reads = _replay(api)
    real, reads = replays._current_job, []

    def damaged_after_the_first_read(replay_id: str) -> Any:
        reads.append(replay_id)
        if len(reads) > 1:
            raise ValueError(MARKER)
        return real(replay_id)

    monkeypatch.setattr(replays, "_current_job", damaged_after_the_first_read)
    with caplog.at_level(logging.WARNING):
        api.call("GET", "/v0/replays/{replay_id}/events", 200, replay_id=key)
    api.check()
    assert len(reads) == 2
    assert [m for m in caplog.messages if key in m and "ending the event stream" in m]


def test_a_lineage_payload_nested_too_deep_is_answered_empty(home: Path) -> None:  # noqa: F811
    from novafabric.lineage._store import LineageStore

    api = Api(home)
    LineageStore(db_path=api.db_path)  # creates the tables
    connection = sqlite3.connect(api.db_path)
    for node, payload in (("a", "[" * 100_000), ("b", '{"kept": 1}')):
        connection.execute(
            "INSERT INTO lineage_nodes (node_id, kind, ref, payload) VALUES (?, 'run', ?, ?)",
            (node, node, payload),
        )
    connection.commit()
    connection.close()

    items = api.call("GET", "/v0/lineage/nodes", 200).json()["items"]
    api.check()
    assert {item["node_id"]: item["payload"] for item in items} == {"a": {}, "b": {"kept": 1}}
