"""replay-chain holds a bounded number of rows on a graph with many paths."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli import lineage as lineage_cli
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.lineage.backends.sqlite import SqliteLineageStore
from novafabric.lineage.federation import shard_query
from novafabric.lineage.store import MAX_CHAIN_ROWS, AbstractLineageStore, NodeRow


def _ladder(db: Path, levels: int) -> None:
    """Two runs per level, each replayed from both runs of the next: 2**levels paths."""
    store = LineageStore(db_path=db)
    for level in range(levels):
        for source in "ab":
            for target in "ab":
                store.insert_edge(
                    LineageEdge(
                        edge_type="replayed_from",
                        source={"kind": "run", "run_id": f"L{level}{source}"},
                        target={"kind": "run", "run_id": f"L{level + 1}{target}"},
                        confidence="declared",
                        capsule_run_id="cap",
                    )
                )
    store.close()


def _cli(db: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[list[dict[str, object]], str]:
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    result = CliRunner().invoke(
        lineage_cli.lineage_app, ["replay-chain", "L0a", "-o", "json"]
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout), result.stderr


@pytest.mark.timeout(60)
def test_cli_cuts_a_ladder_graph_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ladder(tmp_path / "registry.db", 19)
    rows, warnings = _cli(tmp_path / "registry.db", monkeypatch)
    assert len(rows) == MAX_CHAIN_ROWS
    assert f"only the nearest {MAX_CHAIN_ROWS} rows" in warnings


@pytest.mark.parametrize(("limit", "cut"), [(5, True), (6, False)])
def test_cli_limit_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int, cut: bool
) -> None:
    _ladder(tmp_path / "registry.db", 2)  # 2 + 4 = 6 rows
    monkeypatch.setattr(lineage_cli, "MAX_CHAIN_ROWS", limit)
    rows, warnings = _cli(tmp_path / "registry.db", monkeypatch)
    assert len(rows) == limit
    assert ("partial result" in warnings) is cut
    assert [row.get("chain_truncated") for row in rows] == [True if cut else None] * limit


@pytest.mark.parametrize(("limit", "cut"), [(5, True), (6, False)])
def test_shard_says_partial_when_rows_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int, cut: bool
) -> None:
    _ladder(tmp_path / "registry.db", 2)
    monkeypatch.setattr(shard_query, "MAX_CHAIN_ROWS", limit)
    store = SqliteLineageStore(db_path=tmp_path / "registry.db")
    client = TestClient(shard_query.create_shard_app(store=store, site_id="s"))
    body = client.post(
        "/lineage/shard-local-query",
        json={"query_type": "replay_chain", "root_run_id": "L0a", "site_id": "c"},
    ).json()
    assert (len(body["rows"]), body["partial"]) == (limit, cut)


class _ListStore(AbstractLineageStore):
    """A backend that only returns whole chains."""

    def insert(self, edge: LineageEdge) -> None:
        raise NotImplementedError

    def provenance(self, run_id: str, depth: int) -> list[NodeRow]:
        return []

    def blast_radius(self, run_id: str, max_depth: int) -> list[NodeRow]:
        return []

    def replay_chain(self, run_id: str) -> list[NodeRow]:
        return [{"node_id": str(i), "kind": "run", "ref": str(i)} for i in range(3)]


@pytest.mark.parametrize(("limit", "rows", "cut"), [(2, 2, True), (3, 3, False)])
def test_default_bounded_chain_slices(limit: int, rows: int, cut: bool) -> None:
    found, partial = _ListStore().replay_chain_bounded("x", limit)
    assert (len(found), partial) == (rows, cut)


@pytest.mark.parametrize(("steps", "cut"), [(100, False), (101, True)])
def test_cli_json_marks_a_chain_cut_by_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, steps: int, cut: bool
) -> None:
    store = LineageStore(db_path=tmp_path / "registry.db")
    for step in range(steps):
        store.insert_edge(
            LineageEdge(
                edge_type="replayed_from",
                source={"kind": "run", "run_id": "L0a" if step == 0 else f"r{step}"},
                target={"kind": "run", "run_id": f"r{step + 1}"},
                confidence="declared",
                capsule_run_id="cap",
            )
        )
    store.close()
    rows, _ = _cli(tmp_path / "registry.db", monkeypatch)
    assert len(rows) == 100
    assert all(("chain_truncated" in row) is cut for row in rows)
