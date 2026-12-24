"""An agent is credited only with the MCP servers it called itself."""
from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("kuzu")

from novafabric.kg import store as kg_store  # noqa: E402
from novafabric.kg.capsule_ingest import ingest_capsule_dir  # noqa: E402
from novafabric.kg.consumer import CapsuleEventConsumer  # noqa: E402
from novafabric.kg.pipeline import KGIngestionPipeline  # noqa: E402

_NEW_TABLES = ("USES_SERVER", "ATTRIBUTED_TOOL")


def _capsule(base: Path, agent: str, *tools: str) -> Path:
    cap = base / agent
    cap.mkdir()
    (cap / "tool-calls.jsonl").write_text(
        "".join(
            json.dumps({"tool_call_id": f"t{i}", "tool_name": t, "parent_span_id": agent}) + "\n"
            for i, t in enumerate(tools)
        )
    )
    return cap


def _servers(store: kg_store.KGStore, agent: str) -> dict[str, tuple[int, int]]:
    return {
        r["server_id"]: (r["call_count"], r["inferred_call_count"])
        for r in store.query_agent_mcp_servers(agent)
    }


def test_a_shared_tool_name_does_not_share_servers(tmp_path: Path) -> None:
    store = kg_store.KGStore(tmp_path / "kg")
    store.init_schema()
    pipeline = KGIngestionPipeline(store)
    for agent, tools in (("a", ("fs:read", "fs:read")), ("b", ("web:read",)), ("c", ("read",))):
        cap = _capsule(tmp_path, agent, *tools)
        ingest_capsule_dir(pipeline, cap)
        ingest_capsule_dir(pipeline, cap)  # a re-ingest must not add
    assert _servers(store, "a") == {"fs": (2, 0)}
    assert _servers(store, "b") == {"web": (1, 0)}
    assert _servers(store, "c") == {}
    store.close()


def test_a_store_from_before_still_reads_and_marks_its_guesses(tmp_path: Path) -> None:
    old_ddl = [d for d in kg_store.SCHEMA_DDL if not any(t in d for t in _NEW_TABLES)]
    path = tmp_path / "kg"
    store = kg_store.KGStore(path)
    for ddl in old_ddl:
        store._conn.execute(ddl)
    cap = _capsule(tmp_path, "a", "fs:read")
    for agent, server in (("a", "fs"), ("b", "web")):
        # The contribution key an earlier ingest of a's capsule used: its path.
        key = str(cap.resolve()) if agent == "a" else agent
        store.upsert_uses_tool_edge(agent, "read", 1, 0, 0.0, key, contribution_key=key)
        store.upsert_served_by_edge("read", server, 1, 0, 0.0, key, contribution_key=key)
    store.close()

    store = kg_store.KGStore(path, read_only=True)
    assert _servers(store, "a") == {"fs": (1, 1), "web": (1, 1)}
    store.close()

    # Re-ingesting the capsule records what it called and ends the guess.
    store = kg_store.KGStore(path)
    store.init_schema()
    ingest_capsule_dir(KGIngestionPipeline(store), cap)
    assert _servers(store, "a") == {"fs": (1, 0)}
    assert _servers(store, "b") == {"fs": (1, 1), "web": (1, 1)}
    store.close()


@pytest.mark.parametrize("marked", [False, True])
def test_a_zipped_capsule_yields_each_model_call_once(tmp_path: Path, marked: bool) -> None:
    request: dict[str, Any] = {
        "gen_ai.request.model": "m",
        "gen_ai.request.messages": [{"role": "user", "content": "x"}],
    }
    wire: dict[str, Any] = {**request, "model_call_id": "wire"}
    if marked:
        wire["extensions"] = {
            "io.novafabric.record_role": "transport",
            "io.novafabric.logical_call_id": "sdk",
        }
    sdk = {**request, "model_call_id": "sdk", "gen_ai.response.id": "r"}
    with zipfile.ZipFile(tmp_path / "c.zip", "w") as zf:
        zf.writestr("c/model-calls.jsonl", f"{json.dumps(wire)}\n\n{json.dumps(sdk)}\n")

    async def collect() -> list[dict[str, Any]]:
        return [e async for e in CapsuleEventConsumer().iter_from_directory(tmp_path)]

    assert [e["model_call_id"] for e in asyncio.run(collect())] == ["sdk"]


@pytest.mark.parametrize("zipped", [False, True])
def test_a_call_with_only_transport_records_counts_once(tmp_path: Path, zipped: bool) -> None:
    """ADR-0305: with no SDK record, the last attempt stands for the call."""
    attempts = "".join(
        json.dumps(
            {
                "model_call_id": call_id,
                "parent_span_id": "a",
                "gen_ai.request.model": "m",
                "extensions": {
                    "io.novafabric.record_role": "transport",
                    "io.novafabric.logical_call_id": "never-written",
                },
            }
        )
        + "\n"
        for call_id in ("try-1", "try-2")
    )
    store = kg_store.KGStore(tmp_path / "kg")
    store.init_schema()
    pipeline = KGIngestionPipeline(store)
    if zipped:
        with zipfile.ZipFile(tmp_path / "c.zip", "w") as zf:
            zf.writestr("c/model-calls.jsonl", attempts)

        async def feed() -> None:
            async for event in CapsuleEventConsumer().iter_from_directory(tmp_path):
                pipeline.ingest_event(event)

        asyncio.run(feed())
        pipeline.flush_to_store()
    else:
        cap = tmp_path / "c"
        cap.mkdir()
        (cap / "model-calls.jsonl").write_text(attempts)
        assert ingest_capsule_dir(pipeline, cap).ingested == 1
    assert [r["call_count"] for r in store.query_agent_models("a")] == [1]
    store.close()
