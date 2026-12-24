"""A stored record that cannot be read is refused by the ``nova server`` GET routes, not a 500.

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
REFUSED = r"^{} cannot be read \(details in the server log, error ref [0-9a-f]{{12}}\)$"

#: What a seed returns: the database, the table with its key column, the key of the row, and the
#: GET requests that read the row.
Seeded = tuple[Path, str, str, str, list[tuple[str, dict[str, str]]]]


def _api_key(api: Api) -> Seeded:
    keys = api.call("GET", "/v0/api-keys", 200).json()["api_keys"]
    other = next(key["key_id"] for key in keys if key["owner"] == "reader@example.test")
    return api.db_path, "api_keys", "key_id", other, [("/v0/api-keys", {})]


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


CASES: list[tuple[Callable[[Api], Seeded], str, str, str]] = [
    (_api_key, "roles", NOT_JSON, "a stored API key"),
    (_api_key, "roles", f'{{"{MARKER}": 1}}', "a stored API key"),
    (_api_key, "expires_at", MARKER, "a stored API key"),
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
    stored: str,
    what: str,
) -> None:
    api = Api(home)
    db_path, table, key_column, key, reads = seed(api)
    caller = "scim" if seed is _scim_user else "admin"
    for template, names in reads:
        api.call("GET", template, 200, caller=caller, **names)

    connection = sqlite3.connect(db_path)
    changed = connection.execute(
        f"UPDATE {table} SET {column} = ? WHERE {key_column} = ?", (stored, key)
    ).rowcount
    connection.commit()
    connection.close()
    assert changed == 1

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
        if seed is not _policy:
            assert key in logged[0], "the log does not say which record"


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
