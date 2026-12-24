"""``nova server`` routes that load a run whole, or a table whole, are bounded and say so."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.lineage._store import LineageStore  # noqa: E402
from novafabric.lineage._types import LineageEdge  # noqa: E402
from novafabric.server import api_keys, deps, rbac_store, webhooks, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.pagination import encode_cursor  # noqa: E402
from novafabric.server.routes import api_keys as keys_route  # noqa: E402
from novafabric.server.routes import (  # noqa: E402
    lineage,
    orgs,
    roles,
    service_accounts,
    workspaces,
)
from novafabric.server.routes import webhooks as hooks_route  # noqa: E402

from .test_evidence_failed_exports_leave_no_entry import (  # noqa: E402
    CLEAN_RUN,
    _write_capsule,
)

LIMIT = 20_000
SUGGEST = ("GET", "/v0/runs/suggest-register", None)
EXPORT = ("POST", "/v0/evidence", {"run_id": CLEAN_RUN})
REPLAY = ("POST", "/v0/replays", {"run_id": CLEAN_RUN, "mode": "dry_run"})
SCORE = (
    "POST",
    f"/v0/capsules/{CLEAN_RUN}/scores",
    {
        "name": "quality",
        "value": True,
        "value_type": "boolean",
        "source": "judge",
        "evaluator_id": "ci://example/judge@v1",
        "eval_card_digest": "sha256:" + "6" * 64,
    },
)


def _score_of(cdir: Path) -> dict[str, Any]:
    digest = hashlib.sha256((cdir / "capsule.yaml").read_bytes()).hexdigest()
    return {**SCORE[2], "subject": f"sha256:{digest}"}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    root = tmp_path / "runs"
    _write_capsule(root, CLEAN_RUN, unsafe_skips=[])
    app = create_app(ServerConfig(db_path=str(tmp_path / "r.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: root
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("route", "name"),
    [
        (SUGGEST, "model-calls.jsonl"),
        (SUGGEST, "tool-calls.jsonl"),
        (EXPORT, "tool-calls.jsonl"),
        (EXPORT, "energy-receipts.jsonl"),
        (REPLAY, "tool-calls.jsonl"),
        (SCORE, "trace.jsonl"),
        (SCORE, "scores.jsonl"),
    ],
)
def test_a_capsule_file_is_read_at_the_byte_limit_and_over_it_is_413(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: tuple[str, str, Any],
    name: str,
) -> None:
    path = tmp_path / "runs" / CLEAN_RUN / name
    path.write_text("\n" * LIMIT, encoding="utf-8")
    # The records of one run are counted together, so the others leave room for it.
    others = sum(p.stat().st_size for p in path.parent.glob("*.jsonl") if p != path)
    most = LIMIT + others
    monkeypatch.setenv("NOVA_SERVE_MAX_DIFF_BYTES", str(most))
    method, url, body = route
    if route is SCORE:
        body = _score_of(path.parent)
    within = client.request(method, url, json=body)
    assert within.status_code in (200, 201, 202), within.text

    path.write_text("\n" * (most + 1), encoding="utf-8")
    over = client.request(method, url, json=body)
    assert over.status_code == 413, over.text
    error = over.json()["error"]
    assert error["code"] == "capsule_file_too_large"
    assert "NOVA_SERVE_MAX_DIFF_BYTES" in error["message"] and f"{most:,}" in error["message"]


@pytest.mark.parametrize("route", [SUGGEST, EXPORT, REPLAY, SCORE])
def test_a_manifest_over_its_limit_is_413_and_nothing_is_done(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: tuple[str, str, Any],
) -> None:
    cdir = tmp_path / "runs" / CLEAN_RUN
    size = (cdir / "capsule.yaml").stat().st_size
    monkeypatch.setenv("NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES", str(size - 1))
    method, url, body = route
    if route is SCORE:
        body = _score_of(cdir)
    before = {p: p.read_bytes() for p in cdir.rglob("*") if p.is_file()}
    over = client.request(method, url, json=body)
    assert over.status_code == 413, over.text
    assert "capsule.yaml" in over.json()["error"]["message"]
    assert {p: p.read_bytes() for p in cdir.rglob("*") if p.is_file()} == before

    monkeypatch.setenv("NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES", str(size))
    assert client.request(method, url, json=body).status_code in (200, 201, 202)


@pytest.mark.parametrize("walk", ["blast-radius", "provenance"])
def test_a_lineage_walk_says_when_nodes_are_left_out(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, walk: str
) -> None:
    store = LineageStore(db_path=tmp_path / "r.db")
    hub = {"kind": "run", "run_id": "hub"}
    for i in range(3):
        leaf = {"kind": "run", "run_id": f"leaf{i}"}
        source, target = (leaf, hub) if walk == "blast-radius" else (hub, leaf)
        store.insert_edge(
            LineageEdge("derived_from", source, target, confidence="asserted", capsule_run_id="r")
        )

    def ask(rows: int) -> dict[str, Any]:
        monkeypatch.setattr(lineage, "MAX_LIST_ROWS", rows, raising=False)
        answer = client.get(f"/v0/lineage/{walk}", params={"ref": "hub", "depth": 1})
        assert answer.status_code == 200, answer.text
        return answer.json()

    at = ask(3)
    assert (len(at["nodes"]), at["truncated"], at["nodes_truncated"]) == (3, False, False)
    over = ask(2)
    assert (len(over["nodes"]), over["truncated"], over["nodes_truncated"]) == (2, True, True)


def _orgs(db: Path) -> None:
    with workspace_store._get_conn(db) as conn:
        conn.executemany(
            "INSERT INTO organizations VALUES (?, ?, 'n', 't', 'me')",
            [(f"o{i}", f"org{i}") for i in range(3)],
        )


def _workspaces(db: Path) -> None:
    _orgs(db)
    with workspace_store._get_conn(db) as conn:
        conn.executemany(
            "INSERT INTO workspaces VALUES (?, 'o1', ?, 'n', 't', 'me')",
            [(f"w{i}", f"ws{i}") for i in range(3)],
        )


def _accounts(db: Path) -> None:
    with workspace_store._get_conn(db) as conn:
        conn.executemany(
            "INSERT INTO service_accounts (id, name, created_by, created_at)"
            " VALUES (?, ?, 'me', 't')",
            [(f"s{i}", f"name{i}") for i in range(3)],
        )


def _roles(db: Path) -> None:
    with rbac_store._get_conn(db) as conn:
        conn.executemany(
            "INSERT INTO role_assignments (subject, role, assigned_by, assigned_at)"
            " VALUES (?, 'reader', 'me', 't')",
            [(f"subject{i}",) for i in range(3)],
        )


def _keys(db: Path) -> None:
    with api_keys._get_conn(db) as conn:
        conn.executemany(
            "INSERT INTO api_keys (key_id, secret_sha256, owner, roles, workspace, created_at)"
            " VALUES (?, 'x', 'me', '[]', ?, ?)",
            [(f"k{i}", "late" if i == 2 else "early", f"{i}") for i in range(3)],
        )


def _hooks(db: Path) -> None:
    with webhooks._get_conn(db) as conn:
        conn.executemany(
            "INSERT INTO webhooks (hook_id, url, secret_ciphertext, workspace, created_at,"
            " created_by, updated_at) VALUES (?, 'https://example.com', 'x', ?, ?, 'me', 't')",
            [(f"h{i}", "late" if i == 2 else "early", f"{i}") for i in range(3)],
        )


@pytest.mark.parametrize(
    ("fill", "module", "url", "key"),
    [
        (_orgs, orgs, "/v0/orgs", "orgs"),
        (_workspaces, workspaces, "/v0/workspaces", "workspaces"),
        (_workspaces, workspaces, "/v0/workspaces?org_id=o1", "workspaces"),
        (_accounts, service_accounts, "/v0/service-accounts", "service_accounts"),
        (_roles, roles, "/v0/admin/roles", "roles"),
        (_keys, keys_route, "/v0/api-keys", "api_keys"),
        (_hooks, hooks_route, "/v0/webhooks", "webhooks"),
    ],
)
def test_an_admin_list_says_when_rows_are_left_out(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fill: Callable[[Path], None],
    module: Any,
    url: str,
    key: str,
) -> None:
    fill(tmp_path / "r.db")
    everything = client.get(url).json()
    count = len(everything[key])
    assert count >= 3 and everything["truncated"] is False

    monkeypatch.setattr(module, "MAX_LIST_ROWS", count)
    assert client.get(url).json() == everything
    monkeypatch.setattr(module, "MAX_LIST_ROWS", count - 1)
    cut = client.get(url).json()
    assert cut[key] == everything[key][:-1] and cut["truncated"] is True


@pytest.mark.parametrize(
    ("fill", "listing"), [(_keys, api_keys.list_keys), (_hooks, webhooks.list_webhooks)]
)
def test_the_limit_counts_only_the_rows_of_the_callers_workspace(
    tmp_path: Path, fill: Callable[[Path], None], listing: Callable[..., list[dict[str, Any]]]
) -> None:
    db = tmp_path / "r.db"
    fill(db)
    assert [r["workspace"] for r in listing(db_path=db, workspace="late", limit=1)] == ["late"]
    assert len(listing(db_path=db)) == 3


def test_the_offset_listing_builds_only_the_page(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.server.routes import capsules

    root = tmp_path / "runs"
    for name in ("a", "b", "c", "d"):
        (root / name).mkdir()
        (root / name / "capsule.yaml").write_text(f"run_id: {name}\n", encoding="utf-8")
    built: list[str] = []
    summary = capsules._capsule_summary

    def counted(manifest: dict[str, Any]) -> dict[str, Any]:
        built.append(manifest["run_id"])
        return summary(manifest)

    monkeypatch.setattr(capsules, "_capsule_summary", counted)

    def page(offset: int) -> dict[str, Any]:
        built.clear()
        params: dict[str, Any] = {"cursor": encode_cursor(offset), "limit": 2}
        return client.get("/v0/capsules", params=params).json()

    first = page(0)
    assert [i["run_id"] for i in first["items"]] == built == ["d", "c"]
    assert (first["total"], first["next_cursor"]) == (5, encode_cursor(2))
    last = page(3)
    assert [i["run_id"] for i in last["items"]] == built == ["a", CLEAN_RUN]
    assert (last["total"], last["next_cursor"]) == (5, None)
