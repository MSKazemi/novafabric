"""The run tree and lineage routes say when a capsule's seal does not verify.

``/api/runs/{run_id}/tree``, ``/children``, ``/run-lineage``,
``/api/lineage/{run_id}/emit-openlineage`` and ``POST /api/lineage/import``
read capsules; each answer names the ones whose seal is invalid and changes
nothing else.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from _sealed_capsule import seal_home  # noqa: E402
from assurance_challenge import corpus  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
ROOT, OK, BAD, PLAIN = "run-root", "run-child-ok", "run-child-bad", "run-child-plain"


def _edge(source: str, target: str, **extra: Any) -> dict[str, Any]:
    return {
        "edge_id": f"edge-{source}-{target}",
        "edge_type": "spawned",
        "source_run_id": source,
        "target_run_id": target,
        "source": {"kind": "run", "run_id": source},
        "target": {"kind": "run", "run_id": target},
        "direction": "source_to_target",
        "emitter": {"name": "test", "version": "1"},
        "confidence": "declared",
        "capsule_run_id": source,
        "parent_run_id": target,
        "schema_version": "0.1.0",
        "created_at": "2026-10-24T00:00:00.000000Z",
        **extra,
    }


def _store_edge(run_id: str) -> dict[str, Any]:
    """A lineage record in the shape the lineage store imports."""
    return {
        "edge_id": f"edge-{run_id}",
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": run_id},
        "target": {"kind": "asset", "asset_ref": "model:gpt-4o", "registry": "local"},
        "direction": "source_to_target",
        "emitter": {"name": "test", "version": "1"},
        "confidence": "declared",
        "capsule_run_id": run_id,
        "schema_version": "0.1.0",
        "created_at": "2026-10-24T00:00:00.000000Z",
    }


def _capsule(
    base: Path,
    run_id: str,
    *,
    parent: str | None = None,
    sealed: bool = True,
    dir_name: str | None = None,
    edge: dict[str, Any] | None = None,
) -> Path:
    capsule = base / (dir_name or run_id)
    fields = corpus.manifest(created_at="2026-12-02T10:00:00+00:00")
    fields.update(run_id=run_id, command=["python", "agent.py"])
    node = {"run_id": run_id, "parent_run_id": parent, "status": "success"}
    content = {**corpus.files(), "capsule.json": json.dumps(node)}
    if edge is None and parent:
        edge = _edge(run_id, parent)
    if edge:
        content["lineage.jsonl"] = corpus.jsonl(edge)
    written = corpus.write(capsule, content, fields)
    if sealed:
        corpus.seal(capsule, written)
    return capsule


def _tamper(capsule: Path) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    base = tmp_path / "capsules"
    base.mkdir()
    _capsule(base, ROOT)
    # An intact capsule whose edge record claims the flag itself.
    _capsule(base, OK, parent=ROOT, edge=_edge(OK, ROOT, seal_invalid=True))
    bad_edge = _edge(BAD, ROOT, seal_invalid=False)
    _tamper(_capsule(base, BAD, parent=ROOT, edge=bad_edge))
    _capsule(base, PLAIN, parent=ROOT, sealed=False)
    return base


@pytest.fixture
def client(store: Path, tmp_path: Path) -> TestClient:
    return TestClient(create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "r.db"))


def _get(client: TestClient, url: str) -> dict[str, Any]:
    response = client.get(url, headers=HEADERS)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _flags(rows: list[dict[str, Any]], key: str = "run_id") -> dict[str, Any]:
    return {row[key]: row.get("seal_invalid") for row in rows}


# -- tree ---------------------------------------------------------------------


def test_tree_flags_only_the_node_whose_seal_is_invalid(client: TestClient) -> None:
    body = _get(client, f"/api/runs/{ROOT}/tree")
    assert "seal_invalid" not in body["root"]
    assert _flags(body["root"]["children"]) == {OK: None, BAD: True, PLAIN: None}


def test_tree_flags_a_broken_root(client: TestClient, store: Path) -> None:
    _tamper(store / ROOT)
    assert _get(client, f"/api/runs/{ROOT}/tree")["root"]["seal_invalid"] is True


def test_tree_flags_the_directory_the_node_was_read_from(
    client: TestClient, store: Path
) -> None:
    _tamper(_capsule(store, "run-renamed", parent=ROOT, dir_name="another-name"))
    body = _get(client, f"/api/runs/{ROOT}/tree")
    assert _flags(body["root"]["children"])["run-renamed"] is True


def test_tree_flags_a_placeholder_root_and_its_orphans(
    client: TestClient, store: Path
) -> None:
    # No capsule.json for the parent: the root is a placeholder over its directory.
    parent = _capsule(store, "run-parent")
    (parent / "capsule.json").unlink()
    _tamper(_capsule(store, "run-orphan", parent="run-parent"))
    body = _get(client, "/api/runs/run-parent/tree")
    assert body["root"]["is_synthetic"] is True
    assert body["root"]["seal_invalid"] is True
    assert _flags(body["orphans"]) == {"run-orphan": True}


# -- children -----------------------------------------------------------------


def test_children_flags_only_the_broken_child(client: TestClient) -> None:
    body = _get(client, f"/api/runs/{ROOT}/children")
    assert "seal_status" not in body
    assert _flags(body["children"]) == {OK: None, BAD: True, PLAIN: None}


def test_children_says_when_the_parent_seal_is_invalid(
    client: TestClient, store: Path
) -> None:
    _tamper(store / ROOT)
    body = _get(client, f"/api/runs/{ROOT}/children")
    assert body["seal_status"] == "digest_mismatch"
    assert body["seal_reason"]


# -- run-lineage --------------------------------------------------------------


def test_run_lineage_flags_edges_read_from_a_broken_capsule(client: TestClient) -> None:
    body = _get(client, f"/api/runs/{ROOT}/run-lineage")
    assert "seal_status" not in body
    assert _flags(body["edges"], "source_run_id") == {OK: None, BAD: True, PLAIN: None}


def test_run_lineage_says_when_the_asked_run_is_broken(client: TestClient) -> None:
    body = _get(client, f"/api/runs/{BAD}/run-lineage")
    assert body["seal_status"] == "digest_mismatch"
    assert [edge["seal_invalid"] for edge in body["edges"]] == [True]


# -- emit-openlineage ---------------------------------------------------------


@pytest.mark.parametrize("how", ["misspelt", "missing"])
def test_emit_openlineage_says_that_the_seal_config_is_unusable(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """``nova lineage emit-openlineage`` refuses these: a removed seal cannot be ruled out."""
    before = {run: _get(client, f"/api/lineage/{run}/emit-openlineage") for run in (PLAIN, OK)}
    assert not any("seal_status" in body for body in before.values())
    config = tmp_path / "home" / "novaseal.yaml"
    if how == "misspelt":
        config.write_text(config.read_text().replace("merkle_db:", "merkel_db:"))
    else:
        monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "nowhere.yaml"))

    for run, sound in before.items():
        body = _get(client, f"/api/lineage/{run}/emit-openlineage")
        flag = {"seal_status": "invalid", "seal_reason": "seal_config_unusable"}
        assert {k: v for k, v in body.items() if k not in sound} == flag  # no new field
        assert body["event_count"] == sound["event_count"] and body["ok"] is True
        assert "novaseal.yaml" not in json.dumps(body) and "nowhere" not in json.dumps(body)
    # A page that only shows the run does not call it broken.
    assert "seal_status" not in _get(client, f"/api/runs/{PLAIN}/children")


def test_emit_openlineage_flags_a_broken_seal_and_keeps_the_events(
    client: TestClient,
) -> None:
    broken = _get(client, f"/api/lineage/{BAD}/emit-openlineage")
    intact = _get(client, f"/api/lineage/{OK}/emit-openlineage")
    assert broken["seal_status"] == "digest_mismatch"
    assert broken["seal_reason"]
    assert broken["ok"] is True
    assert broken["event_count"] == intact["event_count"] == 2
    assert "seal_status" not in intact


# -- import -------------------------------------------------------------------


@pytest.fixture
def imports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
    """Capsules whose lineage is in the store's shape, one of them edited."""
    seal_home(tmp_path / "home", monkeypatch)
    base = tmp_path / "capsules"
    base.mkdir()
    for run_id, sealed in ((OK, True), (BAD, True), (PLAIN, False)):
        _capsule(base, run_id, sealed=sealed, edge=_store_edge(run_id))
    _tamper(base / BAD)
    app = create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db")
    return TestClient(app), base


def _import(client: TestClient, path: str) -> dict[str, Any]:
    response = client.post("/api/lineage/import", headers=HEADERS, json={"capsule_path": path})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_import_names_the_broken_capsule_and_still_imports(
    imports: tuple[TestClient, Path],
) -> None:
    body = _import(imports[0], BAD)
    assert body["ok"] is True, body
    assert body["imported"] >= 1
    assert body["seal_invalid_runs"] == [BAD]


def test_import_of_a_directory_names_only_the_broken_ones(
    imports: tuple[TestClient, Path],
) -> None:
    client, base = imports
    body = _import(client, str(base))
    assert body["ok"] is True, body
    assert body["file_count"] == 3 and body["imported"] == 3, body
    assert body["seal_invalid_runs"] == [BAD]


@pytest.mark.parametrize("run_id", [OK, PLAIN])
def test_import_of_an_intact_or_unsealed_capsule_adds_no_field(
    imports: tuple[TestClient, Path], run_id: str
) -> None:
    body = _import(imports[0], run_id)
    assert body["ok"] is True, body
    assert "seal_invalid_runs" not in body
