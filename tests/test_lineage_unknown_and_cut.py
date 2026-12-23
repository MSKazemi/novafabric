"""An empty or short lineage answer says why: unknown ref, or cut by depth."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.lineage import lineage_app
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.lineage.analytics.root_cause import rank_root_causes
from novafabric.serve.app import create_app

runner = CliRunner()

_TOKEN = "test-token-lineage-known"
_AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {_TOKEN}"}


def _run(run_id: str) -> dict[str, str]:
    return {"kind": "run", "run_id": run_id}


_ASSET = {"kind": "asset", "asset_ref": "model@1", "registry": "local"}


def _store(db: Path) -> LineageStore:
    """A replays B, B replays C, and A consumed local:model@1."""
    store = LineageStore(db_path=db)
    for source, target, edge_type in (
        ("A", _run("B"), "replayed_from"),
        ("B", _run("C"), "replayed_from"),
        ("A", _ASSET, "consumed"),
    ):
        store.insert_edge(
            LineageEdge(
                edge_type=edge_type, source=_run(source), target=target,
                confidence="observed", capsule_run_id=source,
            )
        )
    return store


def test_routes_resolve_bare_asset_refs_and_say_when_a_ref_is_unknown(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _store(db).close()
    client = TestClient(
        create_app(capsule_dir=tmp_path, token=_TOKEN, db_path=db, static_dir=None)
    )

    def get(path: str) -> dict:
        return client.get(f"/api/lineage/{path}", headers=_AUTH).json()

    found = get("blast-radius/model@1")
    assert found["known"] is True
    assert [n["ref"] for n in found["descendants"]] == ["A"]
    for path in ("blast-radius/nope@1", "provenance/NOPE", "replay-chain/NOPE"):
        assert get(path)["known"] is False, path
    assert get("provenance/C")["known"] is True
    assert get("replay-chain/C")["known"] is True


def test_replay_chain_cli_warns_about_an_unknown_run(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    db = tmp_path / "registry.db"
    _store(db).close()
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    unknown = runner.invoke(lineage_app, ["replay-chain", "NOPE"])
    assert unknown.exit_code == 0, unknown.output
    assert "not a run in the lineage graph" in unknown.output
    known = runner.invoke(lineage_app, ["replay-chain", "C"])
    assert "not a run in the lineage graph" not in known.output


def test_root_cause_says_when_depth_leaves_suspects_unranked(tmp_path: Path) -> None:
    store = _store(tmp_path / "registry.db")
    cut = rank_root_causes(store, "A", depth=1)
    assert any("beyond depth 1" in note for note in cut.notes)
    whole = rank_root_causes(store, "A", depth=5)
    assert not any("beyond depth" in note for note in whole.notes)
    store.close()
