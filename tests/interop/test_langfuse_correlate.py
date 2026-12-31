"""Capsules correlated with traces seen in Langfuse, in a derived receipt (experimental).

The fixtures are the cases where an id alone would mislead: two servers with one trace id,
several runs of one session, one trace sent in three batches, ids NovaFabric derived beside
ids a sender chose, a repeated reading, and a sealed capsule.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from novafabric.interop.langfuse_correlate import (
    Correlation,
    LangfuseCorrelationError,
    TraceSighting,
    correlate_traces,
)
from novafabric.interop.otlp_export import build_trace_request
from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule_finalized
from novafabric.trust.novaseal.local_identity import init_local_identity

_SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "schemas"
     / "langfuse-correlation-v0.schema.json").read_text(encoding="utf-8")
)
TRACE = "0af7651916cd43dd8448eb211c80319c"
SPANS = ("b7ad6b7169203331", "00f067aa0ba902b7", "53995c3f42cd8ad8")


def _native(root: Path, run_id: str = "01HZY0000000000000000000AA") -> Path:
    """A capsule ``nova capture`` could have written: two model calls."""
    directory = root / run_id
    directory.mkdir(parents=True)
    (directory / "capsule.yaml").write_text(yaml.safe_dump({
        "run_id": run_id, "status": "success",
        "created_at": "2026-07-04T00:00:00Z", "finished_at": "2026-07-04T00:00:02Z",
    }))
    call = {"gen_ai.system": "openai", "gen_ai.request.model": "m",
            "started_at": "2026-07-04T00:00:00Z", "finished_at": "2026-07-04T00:00:01Z"}
    (directory / "model-calls.jsonl").write_text((json.dumps(call) + "\n") * 2)
    return directory


def _exported(capsule: Path) -> tuple[str, list[str]]:
    """The trace id and span ids the exporter sends for *capsule*."""
    request = build_trace_request(capsule)
    spans = request["resourceSpans"][0]["scopeSpans"][0]["spans"]
    return spans[0]["traceId"], [span["spanId"] for span in spans]


def _imported(
    root: Path, *spans: str, trace_id: str = TRACE, session: str = "s-1", keep: bool = True
) -> Path:
    """The capsule of one OTLP export of *spans*, as another sender made them."""
    attributes = [
        {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
        {"key": "gen_ai.request.model", "value": {"stringValue": "m"}},
        {"key": "session.id", "value": {"stringValue": session}},
    ]
    payload = {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "sender"}, "spans": [
        {"traceId": trace_id, "spanId": span, "name": "chat", "attributes": attributes,
         "startTimeUnixNano": "1", "endTimeUnixNano": "2"}
        for span in spans
    ]}]}]}
    capsule, _ = write_ingest_capsule_finalized(
        ingest_otlp_json(payload), root, keep_trace_ids=keep
    )
    return capsule


def _seen(
    trace_id: str, *observations: str, source: str = "https://langfuse.example",
    project: str = "p1", complete: bool = True,
) -> TraceSighting:
    return TraceSighting(source, project, trace_id, tuple(observations), complete)


def _only(capsules: list[Path], sightings: list[TraceSighting]) -> Correlation:
    (found,) = correlate_traces(capsules, sightings).correlations
    Draft202012Validator(_SCHEMA).validate(found.model_dump(mode="json"))
    return found


# ── ids NovaFabric derived from the run ──────────────────────────────────


def test_an_exported_run_is_linked_by_the_ids_derived_from_it(tmp_path: Path) -> None:
    capsule = _native(tmp_path)
    trace_id, spans = _exported(capsule)

    found = _only([capsule], [_seen(trace_id, *spans)])

    assert (found.state, found.basis) == ("linked", "derived_id")
    assert [c.run_id for c in found.capsules] == [capsule.name]
    assert (found.observations_missing, found.observations_unexpected) == (0, 0)


def test_one_trace_in_three_batches_is_partial_until_all_are_there(tmp_path: Path) -> None:
    capsule = _native(tmp_path)
    trace_id, spans = _exported(capsule)
    batches = [_seen(trace_id, span) for span in spans]
    assert len(batches) == 3

    two = _only([capsule], batches[:2])
    three = _only([capsule], batches)

    assert (two.state, two.observations_missing) == ("partial", 1)
    assert (three.state, three.observations_missing) == ("linked", 0)


def test_an_observation_the_capsule_does_not_hold_is_not_linked(tmp_path: Path) -> None:
    capsule = _native(tmp_path)
    trace_id, spans = _exported(capsule)

    found = _only([capsule], [_seen(trace_id, *spans, "ffffffffffffffff")])

    assert (found.state, found.observations_unexpected) == ("ambiguous", 1)


def test_a_run_that_was_not_seen_is_pending_and_a_trace_without_a_run_orphaned(
    tmp_path: Path
) -> None:
    capsule = _native(tmp_path)

    report = correlate_traces([capsule], [_seen(TRACE, "a")])

    states = {c.trace_id: (c.state, c.source, len(c.capsules)) for c in report.correlations}
    assert states == {
        _exported(capsule)[0]: ("pending", None, 1),
        TRACE: ("orphaned", "https://langfuse.example", 0),
    }


def test_one_derived_id_on_two_servers_is_linked_on_each_and_stays_apart(tmp_path: Path) -> None:
    capsule = _native(tmp_path)
    trace_id, spans = _exported(capsule)

    report = correlate_traces([capsule], [
        _seen(trace_id, *spans, source="https://a.example"),
        _seen(trace_id, spans[0], source="https://b.example"),
    ])

    assert [(c.source, c.state) for c in report.correlations] == [
        ("https://a.example", "linked"), ("https://b.example", "partial")
    ]


# ── ids a sender chose, kept by the import ───────────────────────────────


def test_an_imported_capsule_keeps_its_source_trace_id_and_is_linked_by_it(
    tmp_path: Path
) -> None:
    capsule = _imported(tmp_path, *SPANS)

    found = _only([capsule], [_seen(TRACE, *SPANS)])

    assert (found.state, found.basis) == ("linked", "preserved_id")
    # The capsule keeps no observation ids, so what it covers cannot be counted.
    assert (found.observations_missing, found.observations_unexpected) == (None, None)


def test_an_import_keeps_no_trace_id_unless_asked_to(tmp_path: Path) -> None:
    capsule = _imported(tmp_path, *SPANS, keep=False)

    assert TRACE not in (capsule / "capsule.yaml").read_text()
    report = correlate_traces([capsule], [_seen(TRACE, *SPANS)])
    assert {c.state for c in report.correlations} == {"orphaned", "pending"}


def test_one_preserved_trace_id_on_two_servers_is_ambiguous(tmp_path: Path) -> None:
    capsule = _imported(tmp_path, *SPANS)

    report = correlate_traces([capsule], [
        _seen(TRACE, *SPANS, source="https://a.example"),
        _seen(TRACE, "other", source="https://b.example"),
    ])

    # The capsule does not say which server its trace came from: neither is picked.
    assert [(c.source, c.state) for c in report.correlations] == [
        ("https://a.example", "ambiguous"), ("https://b.example", "ambiguous")
    ]


def test_one_preserved_trace_id_in_two_projects_is_ambiguous(tmp_path: Path) -> None:
    capsule = _imported(tmp_path, *SPANS)

    report = correlate_traces(
        [capsule], [_seen(TRACE, *SPANS, project="p1"), _seen(TRACE, "x", project="p2")]
    )

    assert {c.state for c in report.correlations} == {"ambiguous"}


def test_three_capsules_of_one_trace_are_listed_and_none_is_picked(tmp_path: Path) -> None:
    capsules = [_imported(tmp_path, span) for span in SPANS]

    found = _only(capsules, [_seen(TRACE, *SPANS)])

    assert found.state == "ambiguous"
    assert sorted(c.run_id for c in found.capsules) == sorted(c.name for c in capsules)


def test_runs_of_one_session_are_not_joined_by_the_session(tmp_path: Path) -> None:
    other = "1bf7651916cd43dd8448eb211c80319d"
    first = _imported(tmp_path, SPANS[0], session="s-1")
    second = _imported(tmp_path, SPANS[1], trace_id=other, session="s-1")

    report = correlate_traces([first, second], [_seen(TRACE, SPANS[0]), _seen(other, SPANS[1])])

    assert [(c.trace_id, c.state, [r.run_id for r in c.capsules]) for c in report.correlations] == [
        (TRACE, "linked", [first.name]), (other, "linked", [second.name]),
    ]
    assert "s-1" not in report.model_dump_json()


def test_a_read_that_stopped_early_is_partial(tmp_path: Path) -> None:
    capsule = _imported(tmp_path, *SPANS)

    assert _only([capsule], [_seen(TRACE, SPANS[0], complete=False)]).state == "partial"


def test_a_read_that_stopped_early_is_partial_also_with_every_id_seen(tmp_path: Path) -> None:
    """The unread pages may hold observations the exported run does not have."""
    capsule = _native(tmp_path)
    trace_id, spans = _exported(capsule)

    found = _only([capsule], [_seen(trace_id, *spans, complete=False)])

    assert (found.state, found.observations_missing) == ("partial", 0)


@pytest.mark.parametrize("trace_id", ["user@example.com", "0" * 32, "g" * 32, "abc"])
def test_a_trace_id_that_is_not_one_is_not_kept(tmp_path: Path, trace_id: str) -> None:
    capsule = _imported(tmp_path, SPANS[0], trace_id=trace_id)

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())

    assert "otlp.trace_ids" not in manifest["metadata"]


# ── the receipt ──────────────────────────────────────────────────────────


def test_a_repeated_reading_gives_the_same_receipt(tmp_path: Path) -> None:
    capsule = _native(tmp_path)
    trace_id, spans = _exported(capsule)
    once = [_seen(trace_id, *spans)]
    again = [_seen(trace_id, spans[1]), _seen(trace_id, *reversed(spans)), *once]

    first, second = _only([capsule], once), _only([capsule, capsule], again)

    assert first == second
    assert first.receipt_id.startswith("sha256:")


def test_a_sealed_capsule_is_read_and_left_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_local_identity(tmp_path / "home")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    capsule = _imported(tmp_path / "runs", *SPANS)
    assert (capsule / ".seal").is_dir()

    def files() -> dict[str, bytes]:
        return {str(p): p.read_bytes() for p in sorted(capsule.rglob("*")) if p.is_file()}

    before = files()

    assert _only([capsule], [_seen(TRACE, *SPANS)]).state == "linked"
    assert files() == before

    manifest = capsule / "capsule.yaml"
    manifest.write_text(manifest.read_text().replace(TRACE, "f" * 32))
    with pytest.raises(LangfuseCorrelationError, match="seal"):
        correlate_traces([capsule], [])


def test_a_record_stream_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    capsule = _native(tmp_path)
    (capsule / "model-calls.jsonl").unlink()
    (capsule / "model-calls.jsonl").mkdir()

    with pytest.raises(LangfuseCorrelationError):
        correlate_traces([capsule], [])


def test_a_folder_that_is_no_capsule_is_refused(tmp_path: Path) -> None:
    with pytest.raises(LangfuseCorrelationError):
        correlate_traces([tmp_path], [])


# ── golden fixture ───────────────────────────────────────────────────────

_GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "langfuse_correlate"


def _golden_report() -> list[dict[str, object]]:
    sightings = [
        TraceSighting(**{**s, "observation_ids": tuple(s["observation_ids"])})
        for s in json.loads((_GOLDEN / "sightings.json").read_text(encoding="utf-8"))
    ]
    report = correlate_traces(sorted((_GOLDEN / "capsules").iterdir()), sightings)
    return report.model_dump(mode="json")["correlations"]


def test_the_golden_capsules_and_sightings_give_the_recorded_receipts() -> None:
    expected = json.loads((_GOLDEN / "expected.json").read_text(encoding="utf-8"))

    found = _golden_report()

    assert found == expected["correlations"]
    for receipt in found:
        Draft202012Validator(_SCHEMA).validate(receipt)


def test_the_golden_cases_say_what_the_fixture_was_written_for() -> None:
    """Said here by hand, so that a regenerated ``expected.json`` cannot change the meaning."""
    cases = [
        (
            str(r["trace_id"])[0] if r["basis"] == "preserved_id" or not r["capsules"]
            else r["capsules"][0]["run_id"][-2:],  # type: ignore[index]
            str(r["source"] or "").removeprefix("https://").split(".")[0],
            r["state"],
            r["basis"],
        )
        for r in _golden_report()
    ]

    assert sorted(cases) == [
        ("1", "one", "linked", "preserved_id"),  # two runs of one session,
        ("2", "one", "linked", "preserved_id"),  # each on its own id; read twice
        ("3", "one", "orphaned", None),
        ("A1", "one", "linked", "derived_id"),  # one trace id on two servers
        ("A1", "two", "partial", "derived_id"),
        ("A2", "one", "linked", "derived_id"),  # sent in three batches
        ("C1", "", "pending", "derived_id"),
    ]
