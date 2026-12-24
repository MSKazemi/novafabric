"""``/v0/lineage`` walks find a bare asset ref and say whether the graph holds the ref.

``known`` must not tell a caller limited to a workspace or tenant that a ref it was
shown nothing about exists: lineage nodes record neither.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.lineage._store import LineageStore  # noqa: E402
from novafabric.lineage._types import LineageEdge, LineageNode, node_id_for  # noqa: E402
from novafabric.server import api_keys, key_binding, rbac_store, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import AuthContext, verify_token  # noqa: E402
from novafabric.server.config import ApiKeysConfig, ServerConfig  # noqa: E402

#: Route, a ref with an answer, a stored ref without one, a ref the graph does not hold.
WALKS = [
    ("provenance?ref=", "m@v1", "lone@v1", "nope@v1"),
    ("blast-radius?ref=", "d@v1", "lone@v1", "nope@v1"),
    ("replay-chain?run_id=", "replayed", "lone-run", "nope-run"),
]


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    key_binding._audit_window.clear()  # noqa: SLF001 — isolate the window per test


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "registry.db"
    store = LineageStore(db_path=path)
    for kind, source, target in (
        ("derived_from", _asset("m@v1"), _asset("d@v1")),
        ("replayed_from", _run("replayed"), _run("original")),
    ):
        store.insert_edge(
            LineageEdge(kind, source, target, confidence="observed", capsule_run_id="r1")
        )
    lone = [
        LineageNode(node_id_for(kind, ref), kind, ref, "r2", {})
        for kind, ref in (("asset", "local:lone@v1"), ("run", "lone-run"))
    ]
    store.replace_capsule_lineage(lone, [], "r2")
    org = workspace_store.create_org("acme", "Acme", "t", db_path=path)
    ws = workspace_store.create_workspace(org["id"], "ml", "ML", "t", db_path=path)
    workspace_store.add_membership("bob@x", "workspace", ws["id"], "reader", "t", db_path=path)
    return path


def _asset(ref: str) -> dict[str, Any]:
    return {"kind": "asset", "registry": "local", "asset_ref": ref}


def _run(run_id: str) -> dict[str, Any]:
    return {"kind": "run", "run_id": run_id}


def _client(db: Path, auth: object | None = None, *, enforce: bool = False) -> TestClient:
    app = create_app(
        ServerConfig(
            db_path=str(db), api_keys=ApiKeysConfig(enforce_workspace_binding=enforce)
        )
    )
    if auth is not None:
        app.dependency_overrides[verify_token] = lambda: auth
    return TestClient(app, raise_server_exceptions=False)


def _reader(**fields: Any) -> AuthContext:
    return AuthContext(subject="ann@x", roles=["reader"], **fields)


def _ask(client: TestClient, path: str, ref: str) -> tuple[Any, list[Any]]:
    response = client.get(f"/v0/lineage/{path}{ref}")
    assert response.status_code == 200, response.text
    body = response.json()
    return body["known"], body["chain"] if "chain" in body else body["nodes"]


@pytest.mark.parametrize(("path", "answered", "lone", "unknown"), WALKS)
def test_a_server_wide_reader_is_told_whether_the_ref_is_known(
    db: Path, path: str, answered: str, lone: str, unknown: str
) -> None:
    client = _client(db, _reader())

    known, nodes = _ask(client, path, answered)
    assert known is True
    assert len(nodes) == 1
    assert _ask(client, path, lone) == (True, [])
    assert _ask(client, path, unknown) == (False, [])


@pytest.mark.parametrize("walk", ["provenance", "blast-radius"])
def test_a_bare_ref_is_echoed_and_keeps_its_kind(db: Path, walk: str) -> None:
    client = _client(db, _reader())

    body = client.get(f"/v0/lineage/{walk}?ref=lone@v1&kind=asset").json()
    assert (body["ref"], body["known"]) == ("lone@v1", True)
    assert client.get(f"/v0/lineage/{walk}?ref=lone@v1&kind=run").json()["known"] is False


def test_a_bare_ref_reports_the_depth_cut(db: Path) -> None:
    LineageStore(db_path=db).insert_edge(
        LineageEdge(
            "derived_from", _asset("d@v1"), _asset("z@v1"), confidence="observed",
            capsule_run_id="r1",
        )
    )

    body = _client(db, _reader()).get("/v0/lineage/provenance?ref=m@v1&depth=1").json()

    assert body["truncated"] is True


@pytest.mark.parametrize(
    "limited",
    [
        pytest.param(_reader(workspace="ml", inherits_subject_roles=False), id="bound-key"),
        pytest.param(AuthContext(subject="bob@x"), id="member"),
        pytest.param(
            SimpleNamespace(**vars(_reader()), tenant_id="00000000-0000-0000-0000-000000000001"),
            id="tenant",
        ),
    ],
)
@pytest.mark.parametrize(("path", "answered", "lone", "unknown"), WALKS)
def test_a_limited_caller_cannot_tell_a_hidden_ref_from_a_missing_one(
    db: Path, limited: object, path: str, answered: str, lone: str, unknown: str
) -> None:
    client = _client(db, limited)

    there = client.get(f"/v0/lineage/{path}{lone}")
    missing = client.get(f"/v0/lineage/{path}{unknown}")

    assert there.json()["known"] is None
    assert there.status_code == missing.status_code == 200
    assert there.text.replace(lone, "REF") == missing.text.replace(unknown, "REF")
    # What the route already showed this caller is unchanged.
    assert _ask(client, path, answered)[0] is True


@pytest.mark.parametrize(("path", "answered", "lone", "unknown"), WALKS)
def test_an_enforced_bound_key_is_refused_the_same_for_every_ref(
    db: Path, path: str, answered: str, lone: str, unknown: str
) -> None:
    client = _client(db, enforce=True)
    key, _ = api_keys.create_key("svc", ["admin"], actor="t", workspace="ml", db_path=db)
    headers = {"Authorization": f"Bearer {key}"}

    answers = [
        client.get(f"/v0/lineage/{path}{ref}", headers=headers)
        for ref in (answered, lone, unknown)
    ]

    assert [a.status_code for a in answers] == [403] * 3
    assert len({a.text for a in answers}) == 1
    assert "known" not in answers[0].json()


def test_a_member_with_a_server_wide_role_is_told(db: Path) -> None:
    rbac_store.assign_role("bob@x", "reader", "t", db_path=db)

    client = _client(db, AuthContext(subject="bob@x"))

    assert _ask(client, "provenance?ref=", "nope@v1") == (False, [])
    assert _ask(client, "provenance?ref=", "lone@v1") == (True, [])
