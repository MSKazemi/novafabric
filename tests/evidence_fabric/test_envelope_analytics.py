"""Both accumulators store an Event Envelope v1 as what it says, and as the same thing.

They read only the flat event of ``POST /capsule``. An envelope, which is all that
``nova capture --emit-spool`` writes, was stored for the tenant ``default``, at the ingest
time, without model or tokens, and nothing said so. An event that names no tenant now goes
under ``(unknown)``, so that no tenant's usage contains it.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")
pytest.importorskip("clickhouse_connect")

from novafabric.capture.spool_sink import (  # noqa: E402
    SpoolSink,
    emit_call_events_from_capsule,
)
from novafabric.evidence_fabric._event_fields import (  # noqa: E402
    UNKNOWN_TENANT,
    analytic_fields,
    invalid_fields,
    missing_required_fields,
)
from novafabric.evidence_fabric.clickhouse_accumulator import ClickHouseAccumulator  # noqa: E402
from novafabric.evidence_fabric.duckdb_accumulator import DuckDBAccumulator  # noqa: E402

_REPO = Path(__file__).parents[2]
_PARITY = _REPO / "collector" / "pkg" / "envelope" / "testdata" / "envelope_parity_cases.json"
_RUN = "01MAK8SZCJEG7BC5SXBDDDGNN3"
_CALLED_AT = "2026-05-12T09:00:00+00:00"
_SPOOL_HEADER = 16

Row = tuple[Any, ...]


def _duckdb_rows(events: list[dict[str, Any]]) -> list[Row]:
    with DuckDBAccumulator(Path(":memory:")) as store:
        assert store.ingest_capsule_events(events) == len(events)
        rows = store._conn.execute(
            "SELECT run_id, event_type, tenant, ts, model, tool_name, tokens_in + tokens_out"
            " FROM capsule_events ORDER BY rowid"
        ).fetchall()
    # DuckDB has "" and 0 where ClickHouse has NULL.
    return [
        (run, kind, tenant, ts.replace(tzinfo=timezone.utc), model or None, tool or None, tokens)
        for run, kind, tenant, ts, model, tool, tokens in rows
    ]


def _clickhouse_rows(events: list[dict[str, Any]]) -> list[Row]:
    client = MagicMock()
    assert ClickHouseAccumulator(client=client).ingest_events(events) == len(events)
    (_, rows), kwargs = client.insert.call_args
    order = ("run_id", "event_type", "tenant", "ts", "model_id", "tool_name", "tokens_total")
    named = [dict(zip(kwargs["column_names"], row, strict=True)) for row in rows]
    return [(*(row[c] for c in order[:-1]), row["tokens_total"] or 0) for row in named]


def _captured(tmp_path: Path, tenant_id: str | None = None) -> list[dict[str, Any]]:
    """What our own capture writes to the spool for one model call and one tool call."""
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    model_call = {
        "gen_ai.response.model": "gpt-4o",
        "gen_ai.system": "openai",
        "gen_ai.usage.input_tokens": 1000,
        "gen_ai.usage.output_tokens": 200,
        "status": "success",
        "started_at": _CALLED_AT,
    }
    tool_call = {"tool_name": "search", "status": "error", "started_at": _CALLED_AT}
    (capsule / "model-calls.jsonl").write_text(json.dumps(model_call) + "\n")
    (capsule / "tool-calls.jsonl").write_text(json.dumps(tool_call) + "\n")
    sink = SpoolSink(tmp_path / "spool")
    sink.emit_event(event_type="RunStarted", run_id=_RUN, agent_id="a", started_at=_CALLED_AT)
    emit_call_events_from_capsule(sink, capsule, run_id=_RUN, agent_id="a")
    sink.close()
    assert sink.dropped == 0
    segments = sorted((tmp_path / "spool").glob("*.jsonl"))
    events = [json.loads(s.read_bytes()[_SPOOL_HEADER:]) for s in segments]
    # Capture has no tenant to give, so the caller of emit_event sets it here.
    return [{**event, "tenant_id": tenant_id} for event in events] if tenant_id else events


@lru_cache(maxsize=1)
def _examples() -> list[dict[str, Any]]:
    """Every Event Envelope v1 kept as a JSON file in the repository."""
    found = []
    for folder in ("schemas", "collector", "examples", "docs", "tests"):
        for path in sorted((_REPO / folder).rglob("*.json")):
            if "node_modules" in path.parts:
                continue
            raw = path.read_bytes()
            if b'"event-envelope/1"' not in raw:
                continue
            value = json.loads(raw)
            if isinstance(value, dict) and value.get("schema_version") == "event-envelope/1":
                found.append(value)
    return found


def _expected(envelope: dict[str, Any]) -> Row:
    """The row an envelope should become, read from it without the code under test."""
    payload = envelope["payload"] or {}
    usage = payload.get("usage", payload)
    return (
        envelope["run_id"],
        envelope["event_type"],
        envelope["tenant_id"] or "(unknown)",
        datetime.fromisoformat(envelope["started_at"]),
        payload.get("model_id") or payload.get("model"),
        payload.get("tool_name"),
        (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0),
    )


def test_every_example_envelope_is_the_same_row_in_both() -> None:
    examples = _examples()
    assert len(examples) >= 1000, "the envelope corpus was not found"
    assert not [e for e in examples if missing_required_fields(e) or invalid_fields(e)]
    expected = [_expected(e) for e in examples]
    # The examples have something to lose: models, tools, tokens, and no tenant.
    assert {bool(row[4]) for row in expected} == {bool(row[5]) for row in expected} == {True, False}
    assert any(row[6] for row in expected)
    assert any(row[2] == "(unknown)" for row in expected)
    duckdb, clickhouse = _duckdb_rows(examples), _clickhouse_rows(examples)
    assert duckdb == expected
    assert clickhouse == expected


def test_every_time_the_go_reader_takes_is_the_same_instant_in_both() -> None:
    cases = json.loads(_PARITY.read_text())["started_at"]
    events = [
        {**_examples()[0], "started_at": case["text"]} for case in cases
    ]
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    expected = [epoch + timedelta(microseconds=int(c["unix_nano"]) // 1000) for c in cases]
    assert [row[3] for row in _duckdb_rows(events)] == expected
    assert [row[3] for row in _clickhouse_rows(events)] == expected


def test_what_capture_writes_reaches_the_report_of_its_tenant(tmp_path: Path) -> None:
    events = _captured(tmp_path, tenant_id="acme")
    called = datetime.fromisoformat(_CALLED_AT)
    rows = [
        (_RUN, "RunStarted", "acme", called, None, None, 0),
        (_RUN, "ModelCallCompleted", "acme", called, "gpt-4o", None, 1200),
        (_RUN, "ToolCallFailed", "acme", called, None, "search", 0),
    ]
    assert _duckdb_rows(events) == rows
    assert _clickhouse_rows(events) == rows

    day = called.replace(tzinfo=None)
    with DuckDBAccumulator(Path(":memory:")) as store:
        store.ingest_capsule_events(events)
        report = store.query_cost_report("acme", day, day + timedelta(hours=1))
        assert (report["gpt-4o"]["calls"], report["gpt-4o"]["estimated_tokens"]) == (1, 1200)
        assert report["gpt-4o"]["cost_usd"] > 0
        # Its own day only: it used to be counted on the day it was ingested.
        assert store.query_cost_report("acme", day + timedelta(days=1), datetime.max) == {}
        assert store.query_cost_report("default", datetime.min, datetime.max) == {}


@pytest.mark.parametrize("store", ["duckdb", "clickhouse"])
def test_an_event_without_a_tenant_is_kept_apart_and_said(
    store: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    events = _captured(tmp_path)  # what `nova capture --emit-spool` really sends
    named = {"run_id": "r", "event_type": "model_call", "tenant": "default", "model": "m"}
    rows_of = _duckdb_rows if store == "duckdb" else _clickhouse_rows
    with caplog.at_level(logging.WARNING):
        rows = rows_of([*events, named])
    assert [row[2] for row in rows] == ["(unknown)"] * 3 + ["default"]
    assert "3 event(s) of an unknown tenant" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        rows_of([named])
    assert caplog.text == ""


@pytest.mark.parametrize(
    ("event", "tenant"),
    [
        ({"tenant": "a"}, "a"),
        ({"tenant_id": "a"}, "a"),
        ({"tenant": "a", "tenant_id": None}, "a"),
        ({"tenant": "a", "tenant_id": "a"}, "a"),
        ({"tenant": "", "tenant_id": "a"}, "a"),
        ({}, UNKNOWN_TENANT),
        ({"tenant_id": None}, UNKNOWN_TENANT),
        ({"tenant_id": ""}, UNKNOWN_TENANT),
        ({"tenant": "a", "tenant_id": "b"}, UNKNOWN_TENANT),  # either may be wrong
    ],
)
def test_whose_event_it_is(event: dict[str, Any], tenant: str) -> None:
    assert analytic_fields({"run_id": "r", "event_type": "x", **event}).tenant == tenant


def test_an_edge_without_a_tenant_is_kept_apart_too(caplog: pytest.LogCaptureFixture) -> None:
    edge = {"from_ref": "a", "to_ref": "b", "edge_type": "t"}
    client = MagicMock()
    with caplog.at_level(logging.WARNING), DuckDBAccumulator(Path(":memory:")) as store:
        store.ingest_edges([edge, {**edge, "tenant_id": "acme"}])
        ClickHouseAccumulator(client=client).ingest_edges([edge, {**edge, "tenant_id": "acme"}])
        assert store.export_arrow("lineage_edges")["tenant"].to_pylist() == ["(unknown)", "acme"]
        assert store.query_lineage_summary("default") == {}
    assert [row[3] for row in client.insert.call_args.args[1]] == ["(unknown)", "acme"]
    assert caplog.text.count("1 edge(s) of an unknown tenant") == 2


def test_a_run_event_that_sums_up_its_calls_is_not_counted_again() -> None:
    payload = {"model_id": "gpt-4o", "input_tokens": 10, "output_tokens": 5, "tool_name": "x"}
    fields = analytic_fields({"run_id": "r", "event_type": "RunCompleted", "payload": payload})
    assert (fields.model, fields.tool_name, fields.tokens_total) == (None, None, None)


@pytest.mark.parametrize(
    ("tokens", "total", "without"),
    [
        ({"input_tokens": 10, "output_tokens": 5}, 15, 0),
        ({"input_tokens": 10, "output_tokens": 0}, 10, 0),
        ({"input_tokens": 10, "output_tokens": None}, None, 1),
        ({"input_tokens": None, "output_tokens": None}, None, 1),
        ({}, None, 1),
    ],
)
def test_a_count_the_envelope_does_not_have_is_not_a_zero(
    tokens: dict[str, Any], total: int | None, without: int
) -> None:
    event = {
        "run_id": "r",
        "event_type": "ModelCallFailed",
        "tenant_id": "acme",
        "payload": {"model_id": "gpt-4o", **tokens},
    }
    assert analytic_fields(event).tokens_total == total
    with DuckDBAccumulator(Path(":memory:")) as store:
        store.ingest_capsule_events([event])
        report = store.query_cost_report("acme", datetime.min, datetime.max)["gpt-4o"]
    # The report keeps the count it has and says the sum leaves some out.
    known = sum(count or 0 for count in tokens.values())
    assert (report["estimated_tokens"], report["calls_without_tokens"]) == (known, without)
    assert report["unpriced_calls"] == without


@pytest.mark.parametrize(
    ("event_type", "fields", "named"),
    [
        ("ModelCallCompleted", {"tenant_id": 7}, "tenant_id"),
        ("ModelCallCompleted", {"payload": {"input_tokens": "x"}}, "payload.input_tokens"),
        ("ModelCallCompleted", {"payload": {"output_tokens": 2**31}}, "payload.output_tokens"),
        ("model_call", {"payload": {"usage": {"input_tokens": [1]}}}, "payload.usage.input_tokens"),
        ("ToolCallCompleted", {"payload": {"tool_name": 5}}, "payload.tool_name"),
        ("lineage_edge", {"tenant_id": 7}, "tenant_id"),
    ],
)
def test_an_envelope_value_that_cannot_be_stored_is_named(
    event_type: str, fields: dict[str, Any], named: str
) -> None:
    assert invalid_fields({"run_id": "r", "event_type": event_type, **fields}) == [named]


def _captured_payload(tmp_path: Path, **record: Any) -> dict[str, Any]:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    call = {
        "gen_ai.request.model": "gpt-4o", "status": "success",
        "gen_ai.usage.input_tokens": 1000, "gen_ai.usage.output_tokens": 3,
    }
    (capsule / "model-calls.jsonl").write_text(json.dumps({**call, **record}) + "\n")
    sink = SpoolSink(tmp_path / "spool")
    emit_call_events_from_capsule(sink, capsule, run_id=_RUN, agent_id="a")
    sink.close()
    [segment] = (tmp_path / "spool").glob("*.jsonl")
    payload = json.loads(segment.read_bytes()[_SPOOL_HEADER:])["payload"]
    assert isinstance(payload, dict)
    return payload


def test_the_counts_of_a_cut_stream_are_not_reported_as_the_whole(tmp_path: Path) -> None:
    payload = _captured_payload(
        tmp_path, status="error", extensions={"io.novafabric.stream_complete": False}
    )
    assert payload["usage_incomplete"] is True
    event = {"run_id": _RUN, "event_type": "ModelCallFailed", "tenant_id": "a", "payload": payload}
    assert invalid_fields(event) == []
    fields = analytic_fields(event)
    assert (fields.tokens_in, fields.tokens_out, fields.usage_reported) == (1000, 3, False)
    now = datetime.now(timezone.utc)
    with DuckDBAccumulator(Path(":memory:")) as store:
        store.ingest_capsule_events([event])
        report = store.query_cost_report("a", now - timedelta(days=1), now + timedelta(days=1))
    assert (report["gpt-4o"]["tokens_in"], report["gpt-4o"]["calls_without_tokens"]) == (1000, 1)


def test_the_tokens_of_a_cut_call_are_not_priced_beside_a_whole_one() -> None:
    def event(kind: str, **payload: Any) -> dict[str, Any]:
        counts = {"model_id": "gpt-4o", "input_tokens": 1000, "output_tokens": 1000}
        return {"run_id": _RUN, "event_type": kind, "tenant_id": "a", "payload": counts | payload}

    whole = event("ModelCallCompleted")
    cut = event("ModelCallFailed", usage_incomplete=True)
    now = datetime.now(timezone.utc)

    def report(*events: dict[str, Any]) -> dict[str, Any]:
        with DuckDBAccumulator(Path(":memory:")) as store:
            store.ingest_capsule_events(list(events))
            found = store.query_cost_report("a", now - timedelta(days=1), now + timedelta(days=1))
        entry = found["gpt-4o"]
        assert isinstance(entry, dict)
        return entry

    alone, both = report(whole), report(whole, cut)
    assert alone["cost_usd"] > 0
    assert (both["cost_usd"], both["unpriced_calls"]) == (alone["cost_usd"], 1)
    assert both["estimated_tokens"] == 4000  # shown, as a lower bound


def test_a_whole_count_carries_no_flag(tmp_path: Path) -> None:
    assert "usage_incomplete" not in _captured_payload(tmp_path)


@pytest.mark.parametrize("flag", [{}, {"usage_incomplete": False}, {"usage_incomplete": None}])
def test_an_event_without_the_flag_is_read_as_before(flag: dict[str, Any]) -> None:
    payload = {"model_id": "m", "input_tokens": 5, "output_tokens": 0, **flag}
    event = {"run_id": "r", "event_type": "ModelCallCompleted", "payload": payload}
    assert analytic_fields(event).usage_reported is True


@pytest.mark.parametrize("payload", [None, [], "text", 5, {"usage": "text"}, {"usage": None}])
def test_a_payload_of_another_shape_is_an_event_without_details(payload: Any) -> None:
    event = {"run_id": "r", "event_type": "ModelCallCompleted", "tenant_id": "a", "payload": payload}
    assert invalid_fields(event) == []
    fields = analytic_fields(event)
    assert (fields.model, fields.tokens_total, fields.usage_reported) == (None, None, False)
