"""``/v0/usage``, its export and SCIM groups hold a bounded number of rows, and say so."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import scim_store, usage  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import (  # noqa: E402
    RateLimitsConfig,
    ScimConfig,
    ServerConfig,
)
from novafabric.server.routes import scim  # noqa: E402
from novafabric.server.routes import usage as usage_route  # noqa: E402

PERIOD = "2026-08"
GROUP = "urn:ietf:params:scim:schemas:core:2.0:Group"
PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    return tmp_path / "r.db"


def _client(db: Path, **config: Any) -> TestClient:
    app = create_app(ServerConfig(db_path=str(db), insecure_no_auth=True, **config))
    return TestClient(app, raise_server_exceptions=False)


def _scim_client(db: Path) -> TestClient:
    config = ServerConfig(db_path=str(db), scim=ScimConfig(enabled=True))
    config.scim_token = "test-provisioning-token"
    headers = {"Authorization": f"Bearer {config.scim_token}"}
    return TestClient(create_app(config), raise_server_exceptions=False, headers=headers)


def _seed_usage(db: Path) -> None:
    """a and b finalized in the period, c still counted; one older period was pruned."""
    conn = usage.open_usage_db(db)
    with conn:
        for workspace, org in (("a", "acme"), ("b", "globex")):
            for metric, total in (("capsules_created", 2), ("bytes_stored", 100)):
                conn.execute(
                    "INSERT INTO usage_rollups VALUES (?, ?, ?, ?, ?, 'x')",
                    (org, workspace, PERIOD, metric, total),
                )
        conn.executemany(
            "INSERT INTO usage_counters VALUES (?, ?, ?, ?, 'x')",
            [
                ("c", PERIOD, "capsules_created", 5),
                ("a", PERIOD, "capsules_created", 2),  # finalized: counted once
            ],
        )
        conn.execute(
            "INSERT INTO usage_pruned_totals VALUES ('a', 'capsules_created', 7, 'x', 'x')"
        )
    conn.close()


def test_usage_answers_at_the_workspace_limit_and_refuses_over_it(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_usage(db)
    client = _client(db)
    monkeypatch.setattr(usage_route, "MAX_LIST_ROWS", 3)
    at = client.get("/v0/usage", params={"period": PERIOD})
    assert at.status_code == 200, at.text
    # By organization, then workspace: acme, default, globex.
    assert [w["workspace"] for w in at.json()["workspaces"]] == ["a", "c", "b"]

    monkeypatch.setattr(usage_route, "MAX_LIST_ROWS", 2)
    over = client.get("/v0/usage", params={"period": PERIOD})
    assert over.status_code == 413 and over.json()["error"]["code"] == "usage_too_large"
    assert "`workspace`" in over.json()["error"]["message"]
    one = client.get("/v0/usage", params={"period": PERIOD, "workspace": "c"})
    assert [w["workspace"] for w in one.json()["workspaces"]] == ["c"]


def test_the_drift_block_adds_up_every_workspace_once(db: Path) -> None:
    _seed_usage(db)
    totals = usage.lifetime_totals(db_path=db)
    by_metric: dict[str, int] = {}
    for metrics in totals.values():
        for metric, total in metrics.items():
            by_metric[metric] = by_metric.get(metric, 0) + total
    assert by_metric == {"capsules_created": 16, "bytes_stored": 200}
    assert usage.lifetime_sums(db_path=db) == by_metric


def test_quota_blocks_are_read_for_the_shown_page_only(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_usage(db)
    quota = {"workspaces": {name: {"max_capsules_hard": 9} for name in "abc"}}
    limits = RateLimitsConfig.model_validate({"enabled": True, "quota": quota})
    client = _client(db, rate_limits=limits)
    asked: list[Any] = []
    totals: Callable[..., Any] = usage.all_time_totals

    def noted(**kwargs: Any) -> Any:
        asked.append(kwargs.get("only"))
        return totals(**kwargs)

    monkeypatch.setattr(usage, "all_time_totals", noted)
    page = client.get("/v0/usage", params={"period": PERIOD, "limit": 1}).json()["workspaces"]
    assert [w["workspace"] for w in page] == ["a"]
    assert page[0]["quota"]["capsules"] == {"usage": 2, "soft": 0, "hard": 9}
    assert asked == [{"a"}]


def test_the_export_answers_at_the_row_limit_and_refuses_over_it(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_usage(db)
    client = _client(db)
    query = {"from": PERIOD, "format": "ndjson"}
    monkeypatch.setattr(usage_route, "MAX_EXPORT_ROWS", 5)
    at = client.get("/v0/usage/export", params=query)
    assert at.status_code == 200 and len(at.text.splitlines()) == 5
    monkeypatch.setattr(usage_route, "MAX_EXPORT_ROWS", 4)
    over = client.get("/v0/usage/export", params=query)
    assert over.status_code == 413 and "fewer periods" in over.json()["error"]["message"]
    one = client.get("/v0/usage/export", params={**query, "org": "acme"})
    assert one.status_code == 200 and len(one.text.splitlines()) == 2


def _group(members: list[str]) -> dict[str, Any]:
    return {
        "schemas": [GROUP],
        "displayName": "g",
        "members": [{"value": member} for member in members],
    }


def _patch(op: str, member: str) -> dict[str, Any]:
    change = (
        {"op": "add", "path": "members", "value": [{"value": member}]}
        if op == "add"
        else {"op": "remove", "path": f'members[value eq "{member}"]'}
    )
    return {"schemas": [PATCH], "Operations": [change]}


def test_a_group_cannot_grow_over_the_member_limit(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scim, "MAX_GROUP_MEMBERS", 2)
    client = _scim_client(db)
    assert client.post("/scim/v2/Groups", json=_group(["u1", "u2", "u3"])).status_code == 413
    assert client.get("/scim/v2/Groups").json()["totalResults"] == 0

    made = client.post("/scim/v2/Groups", json=_group(["u1", "u2", "u2"]))
    assert made.status_code == 201, made.text
    url = f"/scim/v2/Groups/{made.json()['id']}"
    for refused in (
        client.patch(url, json=_patch("add", "u3")),
        client.put(url, json=_group(["u1", "u2", "u3"])),
    ):
        assert refused.status_code == 413, refused.text
        assert "at most 2 members" in refused.json()["detail"]
    assert len(client.get(url).json()["members"]) == 2


def test_a_group_that_is_already_over_the_limit_can_be_read_shrunk_and_deleted(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _scim_client(db)
    group = scim_store.create_group("g", member_ids=["u1", "u2", "u3", "u4"], db_path=db)
    monkeypatch.setattr(scim, "MAX_GROUP_MEMBERS", 2)
    url = f"/scim/v2/Groups/{group.id}"
    assert len(client.get(url).json()["members"]) == 4
    assert len(client.patch(url, json=_patch("remove", "u4")).json()["members"]) == 3
    assert client.delete(url).status_code == 204


def test_member_slugs_come_from_the_database_and_are_limited(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("CREATE TABLE workspaces (id TEXT, org_id TEXT, slug TEXT)")
        conn.execute("CREATE TABLE memberships (principal TEXT, scope_type TEXT, scope_id TEXT)")
        conn.executemany(
            "INSERT INTO workspaces VALUES (?, ?, ?)",
            [("w1", "o1", "one"), ("w2", "o1", "two"), ("w3", "o2", "three"),
             ("w4", "o1", "shared"), ("w5", "o2", "shared"), ("w6", "o3", "other")],
        )
        conn.executemany(
            "INSERT INTO memberships VALUES (?, ?, ?)",
            [("me", "org", "o1"), ("me", "workspace", "w3"), ("you", "org", "o3")],
        )
    conn.close()
    slugs = usage_route._member_workspace_slugs("me", db)
    assert slugs == {"one", "two", "three"}  # "shared" names two workspaces
    monkeypatch.setattr(usage_route, "MAX_LIST_ROWS", 2)
    with pytest.raises(usage_route.PayloadTooLargeError):
        usage_route._member_workspace_slugs("me", db)
