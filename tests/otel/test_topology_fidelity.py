"""What survives of a multi-agent call tree through OTLP import and export.

Synthetic workload. The expected tree is declared here (``TREE``) and both directions are
compared against it. Every assertion records current behaviour; most of it is loss. A change
that keeps more structure should update the numbers on purpose.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.agent_graph import build_agent_graph
from novafabric.otel.genai_emitter import emit_spans
from novafabric.otel.genai_ingest import (
    OTLPIngestError,
    ingest_otlp_json,
    write_ingest_capsule_finalized,
)

MISSING = 99
#: span number -> (parent, kind, name, failed)
TREE: dict[int, tuple[int | None, str, str, bool]] = {
    1: (None, "agent", "orchestrator", False),
    2: (1, "agent", "worker", False),
    3: (1, "agent", "worker", False),  # same name, running in parallel with 2
    4: (2, "model", "m", False),
    5: (4, "tool", "search", True),
    6: (4, "tool", "search", False),  # the retry
    7: (3, "model", "m", False),
    8: (3, "agent", "worker", False),  # nested
    9: (8, "model", "m", False),
    10: (MISSING, "model", "m", False),  # its parent was never exported
}
EVENTS = sum(kind != "agent" for _, kind, _, _ in TREE.values())
EDGES = sum(parent is not None for parent, _, _, _ in TREE.values())


def _sid(number: int) -> str:
    return f"{number:016x}"


def _export() -> dict[str, Any]:
    keys = {
        "agent": "gen_ai.agent.name",
        "model": "gen_ai.request.model",
        "tool": "gen_ai.tool.name",
    }
    operation = {"agent": "invoke_agent", "model": "chat", "tool": "execute_tool"}
    base = 1_760_000_000_000_000_000
    spans = []
    for number, (parent, kind, name, failed) in TREE.items():
        start = base + (2 if number == 3 else number) * 10**9
        spans.append(
            {
                "traceId": "1" * 32,
                "spanId": _sid(number),
                "parentSpanId": _sid(parent) if parent else "",
                "name": f"{operation[kind]} {name}",
                "startTimeUnixNano": str(start),
                "endTimeUnixNano": str(start + 10**9 // 2),
                "status": {"code": 2} if failed else {},
                "attributes": [
                    {"key": "gen_ai.operation.name", "value": {"stringValue": operation[kind]}},
                    {"key": keys[kind], "value": {"stringValue": name}},
                ],
            }
        )
    return {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}


def _imported(tmp_path: Path) -> Path:
    return write_ingest_capsule_finalized(ingest_otlp_json(_export()), tmp_path / "runs")[0]


def _digests(capsule: Path) -> dict[str, str]:
    return {
        str(p.relative_to(capsule)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in capsule.rglob("*")
        if p.is_file()
    }


def _nested_capsule(root: Path) -> Path:
    """A capsule whose records do carry the tree, for the export direction."""
    root.mkdir()
    (root / "capsule.yaml").write_text("run_id: 01SYNTHETICTOPOLOGY0000000\n")
    rows: dict[str, list[dict[str, Any]]] = {"agent": [], "model": [], "tool": []}
    for number, (parent, kind, name, failed) in TREE.items():
        row: dict[str, Any] = {
            "parent_span_id": _sid(parent) if parent else None,
            "status": "error" if failed else "success",
            "started_at": "2026-07-07T10:40:00Z",
            "finished_at": "2026-07-07T10:40:01Z",
        }
        if kind == "agent":
            row.update(span_id=_sid(number), name=name)
        elif kind == "model":
            row.update(model_call_id=_sid(number), **{"gen_ai.request.model": name})
        else:
            row.update(tool_call_id=_sid(number), tool_name=name)
        rows[kind].append(row)
    for file, kind in (("trace", "agent"), ("model-calls", "model"), ("tool-calls", "tool")):
        (root / f"{file}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows[kind]))
    return root


# -- import ---------------------------------------------------------------------


def test_every_model_and_tool_span_is_imported_and_agent_spans_become_one_name() -> None:
    result = ingest_otlp_json(_export())
    assert len(result.model_calls) + len(result.tool_calls) == EVENTS == 6
    assert result.agent_span_count == 4
    assert result.agent == {"agent_name": "orchestrator", "provider": None}


def test_limit_import_keeps_none_of_the_parent_links(tmp_path: Path) -> None:
    capsule = _imported(tmp_path)
    ingest_span = json.loads((capsule / "trace.jsonl").read_text())["span_id"]
    graph = build_agent_graph(capsule)
    events = [n for n in graph.nodes if n.kind in ("model_call", "tool_call")]
    parents = {e.from_: e.to for e in graph.edges if e.type == "span_parent"}
    assert len(events) == EVENTS
    assert EDGES == 9
    # Every event hangs under the capsule's own ingest span, not under its exported parent.
    assert [parents[n.id] for n in events] == [ingest_span] * EVENTS
    # A parent that was really missing looks the same as every parent that was dropped:
    # nothing is noted.
    assert graph.reconstruction_notes is None


def test_a_tool_failure_and_its_retry_both_survive_import() -> None:
    assert [c["status"] for c in ingest_otlp_json(_export()).tool_calls] == ["error", "success"]


# -- export ---------------------------------------------------------------------


def test_the_graph_builder_keeps_the_tree_when_the_records_carry_it(tmp_path: Path) -> None:
    graph = build_agent_graph(_nested_capsule(tmp_path / "native"))
    parents = {e.from_: e.to for e in graph.edges if e.type == "span_parent"}
    kept = sum(parents.get(_sid(n)) == _sid(p) for n, (p, *_) in TREE.items() if p and p != MISSING)
    # Two of the three not kept are the tool calls under a model call: ADR-0124 only accepts
    # a span as a parent (a native tool call names its model call in ``agent_call_id``).
    assert (kept, EDGES) == (6, 9)
    assert any("not found" in n.detail for n in graph.reconstruction_notes)


def test_export_keeps_the_parent_links_that_name_a_recorded_span(tmp_path: Path) -> None:
    capsule = _nested_capsule(tmp_path / "native")
    before = _digests(capsule)
    root, *children = emit_spans(capsule)
    calls, structure = children[:EVENTS], children[EVENTS:]
    assert len(structure) == 3  # agent spans 2, 3 and 8; span 1 is the run's root span
    assert [s["parentSpanId"] for s in structure].count(root["spanId"]) == 2  # 2 and 3
    by_id = {s["spanId"]: s for s in [root, *children]}
    assert {s["parentSpanId"] for s in children} <= set(by_id)
    # Model calls are emitted first (4, 7, 9, 10), then tool calls (5, 6). 4, 7 and 9
    # sit under their agent span; 10 names a span that was never recorded and 5 and 6
    # a model call, so those hang under the root.
    under_root = [c["parentSpanId"] == root["spanId"] for c in calls]
    assert under_root == [False, False, False, True, True, True]
    assert calls[0]["parentSpanId"] != calls[1]["parentSpanId"]  # the two parallel workers
    nested = by_id[calls[2]["parentSpanId"]]
    assert by_id[nested["parentSpanId"]]["name"] == "worker"
    # The failed tool call is exported as an error span; the retry that succeeded is not.
    assert sum(c.get("status", {}).get("code") == "STATUS_CODE_ERROR" for c in children) == 1
    assert _digests(capsule) == before  # exporting does not touch the capsule


def test_export_of_a_cyclic_or_malformed_trace_still_ends_at_the_root(tmp_path: Path) -> None:
    capsule = _nested_capsule(tmp_path / "native")
    rows = [
        {"span_id": _sid(2), "parent_span_id": _sid(3), "name": "a"},
        {"span_id": _sid(3), "parent_span_id": _sid(2), "name": "b"},
        {"span_id": _sid(8), "parent_span_id": ["not", "an", "id"], "name": "c"},
    ]
    (capsule / "trace.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    root, *children = emit_spans(capsule)
    parents = {s["spanId"]: s.get("parentSpanId") for s in children}
    for span_id in parents:
        seen: set[str] = set()
        while span_id != root["spanId"]:
            assert span_id not in seen
            seen.add(span_id)
            span_id = parents[span_id]


def test_limit_a_re_import_needs_a_wrapper_and_keeps_the_failure(
    tmp_path: Path,
) -> None:
    """The emitter returns a span list, not an OTLP request."""
    spans = emit_spans(_nested_capsule(tmp_path / "native"))
    with pytest.raises(OTLPIngestError):
        ingest_otlp_json(spans)
    again = ingest_otlp_json({"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]})
    assert (len(again.model_calls), len(again.tool_calls)) == (4, 2)
    assert [c["status"] for c in again.tool_calls] == ["error", "success"]
    # A provider nobody recorded appears, from the emitter's default.
    assert again.agent == {"agent_name": "agent", "provider": "novafabric"}
