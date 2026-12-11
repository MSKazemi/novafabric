"""JanusGraphLineageStore keys every vertex by its own identity.

The backend keyed vertices by ``run_id``. An asset or artifact endpoint has
none, so it was written as a run with ``run_id == ""``: every such node
collapsed into one vertex and provenance walked through it to unrelated runs.
An asset or artifact is now a vertex labelled with its kind and keyed by its
canonical ref (the identity every other backend uses); an endpoint with no
identity at all is refused before anything is written. ``replay_chain`` is
bounded so that a ``replayed_from`` cycle ends.

Unit tests: the Gremlin traversal source is a mock, no server is needed.
"""

from __future__ import annotations

import sys
import types
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric.lineage._types import LineageEdge
from novafabric.lineage.backends.janusgraph import (
    _MAX_REPLAY_DEPTH,
    JanusGraphLineageStore,
    UnsupportedLineageNodeError,
)


def _store() -> tuple[JanusGraphLineageStore, MagicMock, MagicMock]:
    gremlin_mod = types.ModuleType("gremlin_python")
    with patch.dict(sys.modules, {"gremlin_python": gremlin_mod}):
        store = JanusGraphLineageStore()
    mock_g = MagicMock()
    store._g = mock_g
    connect = MagicMock()
    store._connect = connect  # type: ignore[method-assign]
    return store, mock_g, connect


def _edge(source: dict[str, Any], target: dict[str, Any]) -> LineageEdge:
    return LineageEdge(
        edge_type="consumed",
        source=source,
        target=target,
        confidence="observed",
        capsule_run_id="run-a",
    )


def _insert(store: JanusGraphLineageStore, edge: LineageEdge) -> None:
    with patch.dict(
        sys.modules,
        {"gremlin_python.process.graph_traversal": MagicMock(__=MagicMock())},
    ):
        store.insert(edge)


# ── refused: nothing written, no connection opened ───────────────────────


def test_an_asset_without_an_asset_ref_is_refused_before_any_write() -> None:
    store, mock_g, connect = _store()
    edge = _edge({"kind": "run", "run_id": "run-a"}, {"kind": "asset", "registry": "local"})
    with pytest.raises(UnsupportedLineageNodeError, match="target is an asset"):
        _insert(store, edge)
    assert not mock_g.V.called
    assert not connect.called


def test_an_artifact_without_a_path_is_refused() -> None:
    store, mock_g, _ = _store()
    edge = _edge(
        {"kind": "artifact", "artifact_ref": {"capsule_run_id": "run-a"}},
        {"kind": "run", "run_id": "run-a"},
    )
    with pytest.raises(UnsupportedLineageNodeError, match="source is an artifact"):
        _insert(store, edge)
    assert not mock_g.V.called


def test_an_empty_kind_is_refused() -> None:
    store, mock_g, _ = _store()
    with pytest.raises(UnsupportedLineageNodeError, match="kind"):
        _insert(store, _edge({"kind": "", "run_id": "a"}, {"kind": "run", "run_id": "b"}))
    assert not mock_g.V.called


def test_a_run_node_with_an_empty_run_id_is_refused() -> None:
    store, mock_g, _ = _store()
    with pytest.raises(UnsupportedLineageNodeError):
        _insert(store, _edge({"kind": "run", "run_id": ""}, {"kind": "run", "run_id": "b"}))
    assert not mock_g.V.called


def test_a_non_string_run_id_is_refused() -> None:
    store, _, _ = _store()
    with pytest.raises(UnsupportedLineageNodeError):
        _insert(store, _edge({"run_id": 7}, {"run_id": "b"}))


def test_the_error_is_a_value_error_for_existing_handlers() -> None:
    assert issubclass(UnsupportedLineageNodeError, ValueError)


# ── accepted: run edges, with or without an explicit kind ────────────────


def test_a_run_to_run_edge_is_written() -> None:
    store, mock_g, connect = _store()
    _insert(store, _edge({"kind": "run", "run_id": "run-b"}, {"kind": "run", "run_id": "run-a"}))
    assert connect.called
    assert mock_g.V.called
    has_args = [c.args for c in mock_g.V.return_value.has.call_args_list]
    assert ("run_id", "run-b") in has_args
    assert ("run_id", "run-a") in has_args
    assert ("run_id", "") not in has_args


def test_a_node_without_kind_is_still_a_run() -> None:
    # The pre-existing callers pass {"run_id": ...} with no kind.
    store, mock_g, _ = _store()
    _insert(store, _edge({"run_id": "run-b"}, {"run_id": "run-a"}))
    has_args = [c.args for c in mock_g.V.return_value.has.call_args_list]
    assert ("run_id", "run-b") in has_args
    assert ("run_id", "run-a") in has_args


# ── accepted: asset and artifact endpoints get vertices of their own ─────


def test_an_asset_target_is_keyed_by_its_canonical_ref() -> None:
    """Not by run_id "": two different assets must never share a vertex."""
    store, mock_g, connect = _store()
    edge = _edge(
        {"kind": "run", "run_id": "run-a"},
        {"kind": "asset", "asset_ref": "prompt:summarise@3", "registry": "local"},
    )
    _insert(store, edge)
    assert connect.called
    has_args = [c.args for c in mock_g.V.return_value.has.call_args_list]
    assert ("run_id", "run-a") in has_args
    assert ("asset", "node_ref", "local:prompt:summarise@3") in has_args
    assert ("run_id", "") not in has_args


def test_an_artifact_source_is_keyed_by_its_canonical_ref() -> None:
    store, mock_g, _ = _store()
    edge = _edge(
        {"kind": "artifact", "artifact_ref": {"capsule_run_id": "run-a", "path": "out.csv"}},
        {"kind": "run", "run_id": "run-a"},
    )
    _insert(store, edge)
    has_args = [c.args for c in mock_g.V.return_value.has.call_args_list]
    assert ("artifact", "node_ref", "artifact:run-a:out.csv") in has_args
    assert ("run_id", "") not in has_args


def test_two_assets_get_two_keys() -> None:
    store, mock_g, _ = _store()
    for ref in ("model:a@1", "model:b@1"):
        _insert(
            store,
            _edge({"kind": "run", "run_id": "r"}, {"kind": "asset", "asset_ref": ref}),
        )
    keys = {
        c.args[2]
        for c in mock_g.V.return_value.has.call_args_list
        if len(c.args) == 3 and c.args[0] == "asset"
    }
    assert keys == {"local:model:a@1", "local:model:b@1"}


# ── replay_chain is bounded ──────────────────────────────────────────────


def test_replay_chain_is_bounded_and_skips_revisits() -> None:
    store, mock_g, _ = _store()
    anon = MagicMock()
    with patch.dict(
        sys.modules,
        {"gremlin_python.process.graph_traversal": MagicMock(__=anon)},
    ):
        store.replay_chain("run-a")
    anon.out.assert_called_with("replayed_from")
    anon.out.return_value.simplePath.assert_called_once_with()
    emitted = mock_g.V.return_value.has.return_value.repeat.return_value.emit.return_value
    emitted.times.assert_called_once_with(_MAX_REPLAY_DEPTH)


def test_replay_depth_matches_the_kuzu_ceiling() -> None:
    from novafabric.lineage.backends import kuzu

    assert _MAX_REPLAY_DEPTH == kuzu._MAX_REPLAY_DEPTH
