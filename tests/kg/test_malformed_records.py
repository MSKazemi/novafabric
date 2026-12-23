"""One malformed event record must not abort graph ingest or reconstruction."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from novafabric.agent_graph import build_agent_graph
from novafabric.kg.capsule_ingest import ingest_capsule_dir
from novafabric.kg.consumer import CapsuleEventConsumer
from novafabric.kg.pipeline import KGIngestionPipeline

#: Each makes ``json.loads`` raise something other than ``JSONDecodeError``.
UNDECODABLE = ('{"x": ' + "1" * 5000 + "}", "[" * 100_000 + "]" * 100_000)

GOOD = {"model_call_id": "m1", "gen_ai.request.model": "gpt-4o", "parent_span_id": "a"}


class _Store:
    def upsert_calls_edge(self, **_: Any) -> None:
        pass


def _capsule(root: Path, *lines: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "capsule.yaml").write_text("run_id: r1\n", encoding="utf-8")
    (root / "model-calls.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


def _consume(root: Path) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        return [e async for e in CapsuleEventConsumer().iter_from_directory(root)]

    return asyncio.run(run())


def test_undecodable_lines_are_skipped_not_fatal(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "c", *UNDECODABLE, json.dumps(GOOD))

    result = ingest_capsule_dir(KGIngestionPipeline(_Store()), capsule)  # type: ignore[arg-type]

    assert (result.ingested, result.skipped) == (1, len(UNDECODABLE))
    assert _consume(tmp_path) == [GOOD]
    assert "m1" in {n.id for n in build_agent_graph(capsule).nodes}


def test_non_string_model_call_id_does_not_abort_ingest(tmp_path: Path) -> None:
    odd = {**GOOD, "model_call_id": ["x"]}
    wire = {
        **GOOD,
        "model_call_id": "w1",
        "extensions": {
            "io.novafabric.record_role": "transport",
            "io.novafabric.logical_call_id": "m1",
        },
    }
    capsule = _capsule(tmp_path / "c", json.dumps(odd), json.dumps(wire), json.dumps(GOOD))

    result = ingest_capsule_dir(KGIngestionPipeline(_Store()), capsule)  # type: ignore[arg-type]

    assert (result.ingested, result.skipped) == (2, 0)
    assert _consume(tmp_path) == [odd, GOOD]  # the transport record is still dropped


def test_lone_surrogate_in_an_id_keeps_the_record_in_the_graph(tmp_path: Path) -> None:
    odd = {**GOOD, "model_call_id": "m\ud800", "gen_ai.request.model": "gpt\udfff"}
    capsule = _capsule(tmp_path / "c", json.dumps(odd), json.dumps(GOOD))

    graph = build_agent_graph(capsule)

    labels = {n.id: n.label for n in graph.nodes}
    assert labels["m\\ud800"] == "gpt\\udfff"
    assert labels["m1"] == "gpt-4o"
    assert graph.graph_digest == build_agent_graph(capsule).graph_digest
