"""Tests for federation/coordinator.py (C-4) and federation/summary.py (C-5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from novafabric.lineage._types import LineageEdge
from novafabric.lineage.backends.sqlite import SqliteLineageStore
from novafabric.lineage.federation.coordinator import (
    _dedup_rows,
    create_coordinator_app,
)
from novafabric.lineage.federation.summary import SiteSummaryEntry

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_store(tmp_path: Path, tag: str) -> SqliteLineageStore:
    """Return a seeded SqliteLineageStore with a unique set of nodes."""
    store = SqliteLineageStore(db_path=tmp_path / f"lin_{tag}.db", site_id=tag)
    store.insert(
        LineageEdge(
            edge_type="contains",
            source={"kind": "run", "run_id": f"run-{tag}-A"},
            target={"kind": "run", "run_id": f"run-{tag}-B"},
            confidence="high",
            capsule_run_id=f"cap-{tag}",
        )
    )
    return store


def _shard_response_for(store: SqliteLineageStore, site_id: str) -> dict:
    """Simulate a shard response by directly calling the store."""
    rows = store.provenance(run_id=f"run-{site_id}-A", depth=5)
    node_rows = [
        {"node_id": r["node_id"], "kind": r["kind"], "ref": r["ref"]} for r in rows
    ]
    return {"site_id": site_id, "rows": node_rows, "partial": False}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def coordinator_client() -> TestClient:
    app = create_coordinator_app(site_id="coordinator-test")
    return TestClient(app)


# ---------------------------------------------------------------------------
# C-4: coordinator fan-out tests (using respx-style mock via httpx)
# ---------------------------------------------------------------------------


def test_federation_query_merges_rows(tmp_path: Path) -> None:
    """Coordinator merges rows from 3 shards and deduplicates shared nodes."""
    store_a = _make_store(tmp_path, "site-a")
    store_b = _make_store(tmp_path, "site-b")
    store_c = _make_store(tmp_path, "site-c")

    # Insert a shared node (same run_id → same node_id) in all three stores
    shared_edge = LineageEdge(
        edge_type="spawned",
        source={"kind": "run", "run_id": "shared-run"},
        target={"kind": "run", "run_id": "shared-child"},
        confidence="high",
        capsule_run_id="shared-cap",
    )
    for s in (store_a, store_b, store_c):
        s.insert(shared_edge)

    resp_a = _shard_response_for(store_a, "site-a")
    resp_b = _shard_response_for(store_b, "site-b")
    resp_c = _shard_response_for(store_c, "site-c")

    # Manually add shared-child row to all three (provenance of run-site-x-A won't include it)
    shared_row = {"node_id": "SHARED_NODE_ID", "kind": "run", "ref": "shared-child"}
    resp_a["rows"].append(shared_row)
    resp_b["rows"].append(shared_row)
    resp_c["rows"].append(shared_row)

    site_responses = {
        "http://site-a:8000": resp_a,
        "http://site-b:8000": resp_b,
        "http://site-c:8000": resp_c,
    }

    async def _mock_post(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        base = url.rsplit("/lineage/shard-local-query", 1)[0]
        data = site_responses.get(base, {"site_id": "unknown", "rows": [], "partial": False})
        return httpx.Response(200, json=data)

    with patch.object(httpx.AsyncClient, "post", new=_mock_post):
        app = create_coordinator_app(
            site_id="coordinator",
            sites=["http://site-a:8000", "http://site-b:8000", "http://site-c:8000"],
        )
        client = TestClient(app)
        resp = client.post(
            "/federation/query",
            json={
                "query_type": "provenance",
                "root_run_id": "run-site-a-A",
                "max_depth": 5,
                "sites": ["http://site-a:8000", "http://site-b:8000", "http://site-c:8000"],
            },
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["site_count"] == 3
    assert body["dedup_count"] >= 1, "Shared node should have been deduped"
    assert isinstance(body["rows"], list)
    assert body["partial"] is False


def test_federation_query_partial_on_offline_site(tmp_path: Path) -> None:
    """Coordinator marks partial=True when any site returns 5xx."""
    store_a = _make_store(tmp_path, "site-a")
    resp_a = _shard_response_for(store_a, "site-a")

    call_count = 0

    async def _mock_post_with_failure(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if "site-b" in url:
            return httpx.Response(500, json={"detail": "Internal Server Error"})
        return httpx.Response(200, json=resp_a)

    with patch.object(httpx.AsyncClient, "post", new=_mock_post_with_failure):
        app = create_coordinator_app(
            site_id="coordinator", sites=["http://site-a:8000", "http://site-b:8000"]
        )
        client = TestClient(app)
        resp = client.post(
            "/federation/query",
            json={
                "query_type": "provenance",
                "root_run_id": "run-site-a-A",
                "max_depth": 5,
                "sites": ["http://site-a:8000", "http://site-b:8000"],
            },
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["partial"] is True, "partial must be True when a site returns 500"


def test_federation_query_empty_sites() -> None:
    """Empty site list returns empty rows with zero dedup."""
    app = create_coordinator_app(site_id="coordinator")
    client = TestClient(app)
    resp = client.post(
        "/federation/query",
        json={
            "query_type": "provenance",
            "root_run_id": "any-run",
            "max_depth": 5,
            "sites": [],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["rows"] == []
    assert body["site_count"] == 0
    assert body["dedup_count"] == 0


def test_dedup_rows_removes_duplicate_node_ids() -> None:
    rows = [
        {"node_id": "abc", "kind": "run", "ref": "r1"},
        {"node_id": "def", "kind": "run", "ref": "r2"},
        {"node_id": "abc", "kind": "run", "ref": "r1"},  # duplicate
    ]
    result = _dedup_rows(rows)
    assert len(result) == 2
    assert result[0]["node_id"] == "abc"
    assert result[1]["node_id"] == "def"


def test_dedup_count_in_response(tmp_path: Path) -> None:
    """dedup_count must equal the number of rows removed by deduplication."""
    dup_row = {"node_id": "DUP_ID", "kind": "run", "ref": "dup-run"}
    resp_a = {"site_id": "site-a", "rows": [dup_row], "partial": False}
    resp_b = {"site_id": "site-b", "rows": [dup_row], "partial": False}

    async def _mock_dup(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        if "site-a" in url:
            return httpx.Response(200, json=resp_a)
        return httpx.Response(200, json=resp_b)

    with patch.object(httpx.AsyncClient, "post", new=_mock_dup):
        app = create_coordinator_app(
            site_id="coordinator", sites=["http://site-a:8000", "http://site-b:8000"]
        )
        client = TestClient(app)
        resp = client.post(
            "/federation/query",
            json={
                "query_type": "provenance",
                "root_run_id": "any",
                "max_depth": 5,
                "sites": ["http://site-a:8000", "http://site-b:8000"],
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["dedup_count"] == 1
    assert len(body["rows"]) == 1


# ---------------------------------------------------------------------------
# C-5: summary endpoint tests
# ---------------------------------------------------------------------------


def test_summary_returns_200() -> None:
    app = create_coordinator_app(site_id="coordinator")
    client = TestClient(app)
    resp = client.get("/federation/summary")
    assert resp.status_code == 200


def test_summary_response_shape() -> None:
    app = create_coordinator_app(site_id="coordinator")
    client = TestClient(app)
    resp = client.get("/federation/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert "entries" in body
    assert "source" in body
    assert body["source"] == "summary"
    assert "refreshed_at" in body
    assert isinstance(body["entries"], list)


def test_summary_with_fetch_fn() -> None:
    """Summary should serve data from the provided fetch_fn."""
    entries = [
        SiteSummaryEntry(
            source_site_id="site-alpha",
            target_site_id="site-beta",
            edge_type="delegated_to",
            count=42,
        )
    ]
    app = create_coordinator_app(
        site_id="coordinator",
        summary_fetch_fn=lambda: entries,
        summary_refresh_interval=0.0,
    )
    client = TestClient(app)
    # Trigger startup to populate the cache
    with client:
        resp = client.get("/federation/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["entries"]) == 1
    assert body["entries"][0]["source_site_id"] == "site-alpha"
    assert body["entries"][0]["count"] == 42


# ---------------------------------------------------------------------------
# review replay-lineage-registry-19: the site list is configuration, not a request field
# ---------------------------------------------------------------------------


def _post(app: Any, **body: Any) -> httpx.Response:
    payload = {"query_type": "provenance", "root_run_id": "r", "max_depth": 5, **body}
    return TestClient(app).post("/federation/query", json=payload)


def test_a_url_the_operator_did_not_configure_is_refused_and_never_contacted() -> None:
    contacted: list[str] = []

    async def _spy(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        contacted.append(url)
        return httpx.Response(200, json={"rows": [], "partial": False})

    app = create_coordinator_app(site_id="c", sites=["http://site-a:8000"])
    with patch.object(httpx.AsyncClient, "post", new=_spy):
        resp = _post(app, sites=["http://169.254.169.254/latest/meta-data"])
    assert resp.status_code == 422
    assert contacted == []


def test_an_omitted_site_list_queries_every_configured_site() -> None:
    contacted: list[str] = []

    async def _spy(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        contacted.append(url)
        return httpx.Response(200, json={"rows": [], "partial": False})

    app = create_coordinator_app(site_id="c", sites=["http://site-a:8000", "http://site-b:8000/"])
    with patch.object(httpx.AsyncClient, "post", new=_spy):
        resp = _post(app)
    assert resp.status_code == 200 and resp.json()["site_count"] == 2
    assert sorted(contacted) == [
        "http://site-a:8000/lineage/shard-local-query",
        "http://site-b:8000/lineage/shard-local-query",
    ]


def test_a_configured_site_may_be_named_with_or_without_a_trailing_slash() -> None:
    async def _ok(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(200, json={"rows": [], "partial": False})

    app = create_coordinator_app(site_id="c", sites=["http://site-a:8000/"])
    with patch.object(httpx.AsyncClient, "post", new=_ok):
        assert _post(app, sites=["http://site-a:8000"]).status_code == 200


def test_the_request_site_list_is_bounded() -> None:
    app = create_coordinator_app(site_id="c", sites=["http://site-a:8000"])
    assert _post(app, sites=[f"http://s{i}:1" for i in range(65)]).status_code == 422


def test_the_configured_site_list_is_bounded_and_validated() -> None:
    with pytest.raises(ValueError, match="at most"):
        create_coordinator_app(site_id="c", sites=[f"http://s{i}:1" for i in range(65)])
    with pytest.raises(ValueError, match="http"):
        create_coordinator_app(site_id="c", sites=["file:///etc/passwd"])


# ---------------------------------------------------------------------------
# A site that did not answer makes the result partial, never "no rows"
# ---------------------------------------------------------------------------

_GOOD_ROW = {"node_id": "N1", "kind": "run", "ref": "r1"}


def _two_site_query(site_b_response: httpx.Response) -> dict[str, Any]:
    """Query site-a (a good answer) and site-b (*site_b_response*); return the body."""

    async def _mock(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        if "site-b" in url:
            return site_b_response
        return httpx.Response(200, json={"site_id": "a", "rows": [_GOOD_ROW], "partial": False})

    app = create_coordinator_app(
        site_id="c", sites=["http://site-a:8000", "http://site-b:8000"]
    )
    with patch.object(httpx.AsyncClient, "post", new=_mock):
        resp = _post(app)
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


@pytest.mark.parametrize("status", [401, 403, 404, 422, 302])
def test_a_non_2xx_site_is_partial_even_with_a_json_body(status: int) -> None:
    body = _two_site_query(httpx.Response(status, json={"detail": "nope"}))
    assert body["partial"] is True
    assert body["rows"] == [_GOOD_ROW]


@pytest.mark.parametrize(
    "payload",
    [
        {"detail": "Not Found"},  # no rows at all
        {"rows": None, "partial": False},
        {"rows": "N1", "partial": False},
        {"rows": ["N1"], "partial": False},  # a row that is not an object
        {"rows": []},  # no partial flag: not a shard answer
        {"rows": [], "partial": "false"},  # a string is not the flag
        [_GOOD_ROW],  # not an object
    ],
)
def test_a_malformed_2xx_body_is_partial(payload: Any) -> None:
    body = _two_site_query(httpx.Response(200, json=payload))
    assert body["partial"] is True
    assert body["rows"] == [_GOOD_ROW]


def test_a_body_that_is_not_json_is_partial() -> None:
    body = _two_site_query(httpx.Response(200, content=b"<html>proxy login</html>"))
    assert body["partial"] is True


def test_a_well_formed_empty_answer_is_complete() -> None:
    """The edge: a real shard answer with no rows is a complete "none", not partial."""
    body = _two_site_query(httpx.Response(200, json={"site_id": "b", "rows": [], "partial": False}))
    assert body["partial"] is False
    assert body["rows"] == [_GOOD_ROW]


def test_a_site_reporting_partial_keeps_its_rows_and_marks_the_result() -> None:
    other = {"node_id": "N2", "kind": "run", "ref": "r2"}
    body = _two_site_query(httpx.Response(200, json={"rows": [other], "partial": True}))
    assert body["partial"] is True
    assert {r["node_id"] for r in body["rows"]} == {"N1", "N2"}


@pytest.mark.parametrize("depth", [0, -1, 21, 10**9])
def test_the_request_depth_is_bounded(depth: int) -> None:
    contacted: list[str] = []

    async def _spy(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        contacted.append(url)
        return httpx.Response(200, json={"rows": [], "partial": False})

    app = create_coordinator_app(site_id="c", sites=["http://site-a:8000"])
    with patch.object(httpx.AsyncClient, "post", new=_spy):
        assert _post(app, max_depth=depth).status_code == 422
    assert contacted == []


def test_the_deepest_allowed_depth_is_accepted() -> None:
    async def _ok(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(200, json={"rows": [], "partial": False})

    app = create_coordinator_app(site_id="c", sites=["http://site-a:8000"])
    with patch.object(httpx.AsyncClient, "post", new=_ok):
        assert _post(app, max_depth=20).status_code == 200


@pytest.mark.parametrize("node_id", [None, "", 7])
def test_row_without_a_node_id_marks_the_answer_partial(node_id: object) -> None:
    """Rows are merged on ``node_id``: without one, different nodes merged into one."""
    bad = {"kind": "run", "ref": "r1"}
    if node_id is not None:
        bad["node_id"] = node_id
    body = _two_site_query(httpx.Response(200, json={"rows": [bad], "partial": False}))
    assert body["partial"] is True
