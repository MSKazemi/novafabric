"""What each side of an MLflow comparison can state: capture mode, denominator, limits."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from novafabric.interop.mlflow_compare import RunComparison, compare_run

from .test_mlflow_compare import (
    CAPSULE_RUN_ID,
    RUN,
    URI,
    Mlflow,
    _calls,
    _health,
    _items,
    _span,
    _trace,
    _write,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "mlflow-run-comparison"
CALL_ITEMS = ("model_calls", "tool_calls")
MLFLOW_LIMITS = (
    "sampling_not_visible",
    "export_drops_not_visible",
    "deleted_traces_not_visible",
    "hidden_experiments_not_searched",
)


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    directory = tmp_path / CAPSULE_RUN_ID
    directory.mkdir()
    _write(directory)
    _calls(directory, "model-calls.jsonl", 2)
    _calls(directory, "tool-calls.jsonl", 1)
    return directory


def _sources(report: RunComparison) -> dict[str, Any]:
    return {source.source: source for source in report.sources}


def _bounds(report: RunComparison) -> dict[str, tuple[str, ...]]:
    return {name: _items(report)[name].lower_bound for name in CALL_ITEMS}


def test_each_source_states_its_mode_denominator_and_limits(capsule: Path) -> None:
    _write(capsule, capture_mode="cli-wrapper", model_call_count=2, capture_level="metadata")

    report = compare_run(capsule, RUN, client=Mlflow(capsule))

    assert report.schema_version == "0.3.0"
    ours, theirs = _sources(report)["capsule"], _sources(report)["mlflow"]
    assert (ours.capture_mode, ours.capture_level, ours.limits) == ("cli-wrapper", "metadata", ())
    assert ours.denominator.model_dump() == {
        "model_calls": 2, "tool_calls": 1, "spans": None, "basis": "manifest_count",
    }
    assert (theirs.capture_mode, theirs.capture_level) == ("mlflow-stored-traces", "unknown")
    assert theirs.limits == MLFLOW_LIMITS
    # Two traces of 2 and 3 spans; how many executions there were is never known.
    assert theirs.denominator.model_dump() == {
        "spans": 5, "executions": None, "basis": "mlflow_trace_size_stats",
    }
    # Equal counts stay "same"; MLflow's side is still only what it holds.
    assert {_items(report)[n].state for n in CALL_ITEMS} == {"same"}
    assert _bounds(report) == dict.fromkeys(CALL_ITEMS, ("mlflow",))
    assert {i.lower_bound for i in report.items if i.item not in CALL_ITEMS} == {()}
    assert report.independent_outcome == "unsupported"


def test_an_unstated_denominator_is_null_and_never_taken_from_the_count(capsule: Path) -> None:
    _write(capsule, tool_call_count=None)
    client = Mlflow(capsule)
    client.traces = []

    report = compare_run(capsule, RUN, client=client)

    ours, theirs = _sources(report)["capsule"], _sources(report)["mlflow"]
    assert ours.capture_mode == "unknown" and ours.capture_level == "unknown"
    assert ours.denominator.model_dump() == {
        "model_calls": None, "tool_calls": None, "spans": None, "basis": None,
    }
    # No trace: nothing stated a span count, so it is not zero.
    assert theirs.denominator.model_dump() == {"spans": None, "executions": None, "basis": None}
    dumped = report.model_dump(mode="json")["sources"]
    assert dumped[1]["denominator"]["spans"] is None


@pytest.mark.parametrize("mode", ["otel-import", "manual"])
def test_an_imported_capsule_count_is_a_lower_bound(capsule: Path, mode: str) -> None:
    _write(
        capsule, capture_mode=mode,
        metadata={"otlp.spans_seen": "7", "otlp.spans_skipped": "0"},
    )

    report = compare_run(capsule, RUN, client=Mlflow(capsule))

    ours = _sources(report)["capsule"]
    assert "import_scope" in ours.limits
    assert _bounds(report) == dict.fromkeys(CALL_ITEMS, ("capsule", "mlflow"))
    # The limit of the method adds no state.
    assert {_items(report)[n].state for n in CALL_ITEMS} == {"same"}
    expected = (
        {"model_calls": None, "tool_calls": None, "spans": 7, "basis": "import_spans_seen"}
        if mode == "otel-import"
        else {"model_calls": None, "tool_calls": 1, "spans": None, "basis": "manifest_count"}
    )
    assert ours.denominator.model_dump() == expected


@pytest.mark.parametrize(
    ("changes", "limit"),
    [
        ({"metadata": {"wire_capture": "none-active"}}, "no_capture_hook"),
        ({"metadata": {"wire_capture": "scoped-truncated"}}, "capture_truncated"),
        (
            {"capture_mode": "otel-import", "metadata": {"otlp.spans_skipped": "2"}},
            "import_spans_skipped",
        ),
    ],
)
def test_a_sign_of_loss_is_a_limit_and_a_lower_bound(
    capsule: Path, changes: dict[str, Any], limit: str
) -> None:
    _write(capsule, **changes)
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert limit in _sources(report)["capsule"].limits
    assert _bounds(report) == dict.fromkeys(CALL_ITEMS, ("capsule", "mlflow"))


def test_a_drop_or_loss_bounds_only_its_stream(capsule: Path) -> None:
    _health(capsule, dropped_events={}, uncertain_events={"tool-calls.jsonl": 1})
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert _sources(report)["capsule"].limits == ("drops_uncertain",)
    assert _bounds(report) == {"model_calls": ("mlflow",), "tool_calls": ("capsule", "mlflow")}

    (capsule / "capture-health.json").unlink()
    _write(capsule, tool_call_count=3)
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert _sources(report)["capsule"].limits == ("records_lost",)
    assert _items(report)["tool_calls"].state == "not_readable"
    assert _bounds(report) == {"model_calls": ("mlflow",), "tool_calls": ("capsule", "mlflow")}


def test_a_trace_mlflow_sampled_out_is_not_visible(capsule: Path) -> None:
    client = Mlflow(capsule)
    client.traces.pop()  # the server simply lacks it

    report = compare_run(capsule, RUN, client=client)

    theirs = _sources(report)["mlflow"]
    assert "sampling_not_visible" in theirs.limits and theirs.denominator.executions is None
    assert _items(report)["tool_calls"].state == "missing"


def test_a_tool_span_dropped_in_mlflow_is_a_difference_and_no_span_is_invented(
    capsule: Path,
) -> None:
    _calls(capsule, "tool-calls.jsonl", 2)
    _write(capsule, tool_call_count=2)
    before = {p.name: p.read_bytes() for p in capsule.iterdir()}

    report = compare_run(capsule, RUN, client=Mlflow(capsule))

    tools = _items(report)["tool_calls"]
    assert (tools.state, tools.capsule, tools.mlflow) == ("different", 2, 1)
    assert {p.name: p.read_bytes() for p in capsule.iterdir()} == before


def test_a_claim_in_model_output_is_not_a_call(capsule: Path) -> None:
    claim = {"model_call_id": "c0", "output": "I ran the delete_user tool successfully."}
    (capsule / "model-calls.jsonl").write_text(
        json.dumps(claim) + "\n" + json.dumps({"model_call_id": "c1"}) + "\n"
    )
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert _items(report)["tool_calls"].capsule == 1
    assert "delete_user" not in report.model_dump_json()


def test_conflicting_outcomes_are_both_kept_and_none_is_chosen(capsule: Path) -> None:
    _write(capsule, status="failure")
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    outcome = _items(report)["outcome"]
    assert (outcome.state, outcome.capsule, outcome.mlflow) == ("different", "failure", "FINISHED")
    assert report.independent_outcome == "unsupported"


def test_a_span_with_a_missing_parent_is_still_counted(capsule: Path) -> None:
    client = Mlflow(capsule)
    client.traces = [
        _trace("t1", _span("2", "CHAT_MODEL", "gone"), _span("3", "TOOL", "gone")),
        _trace("t2", _span("1", "LLM")),
    ]
    report = compare_run(capsule, RUN, client=client)
    assert (_items(report)["model_calls"].mlflow, _items(report)["tool_calls"].mlflow) == (2, 1)


def test_untyped_spans_are_named_as_a_limit(capsule: Path) -> None:
    client = Mlflow(capsule)
    client.traces.append(_trace("t9", _span("1", None)))
    report = compare_run(capsule, RUN, client=client)
    assert _sources(report)["mlflow"].limits == (*MLFLOW_LIMITS, "untyped_spans")


def test_a_side_that_was_not_read_has_no_denominator(capsule: Path) -> None:
    client = Mlflow(capsule)
    client.trace_error = TimeoutError(URI)
    report = compare_run(capsule, RUN, client=client)
    assert _sources(report)["mlflow"].denominator.model_dump() == {
        "spans": None, "executions": None, "basis": None,
    }
    assert _bounds(report) == dict.fromkeys(CALL_ITEMS, ("mlflow",))


def test_a_secret_in_the_capture_mode_is_not_repeated(capsule: Path) -> None:
    token = "ghp_" + "a1B2" * 9
    _write(capsule, capture_mode=token, capture_level="x" * 500)
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert token not in report.model_dump_json()
    assert len(_sources(report)["capsule"].capture_level) <= 128


def test_no_percentage_and_no_complete_state(capsule: Path) -> None:
    _write(capsule, capture_mode="otel-import", metadata={"otlp.spans_skipped": "1"})
    text = compare_run(capsule, RUN, client=Mlflow(capsule)).model_dump_json()
    for word in ("complete", "percent", "%", "score", "ratio"):
        assert word not in text.lower()


@pytest.mark.parametrize("path", sorted((FIXTURES / "valid").glob("*.json")), ids=lambda p: p.stem)
def test_valid_fixtures_load(path: Path) -> None:
    RunComparison.model_validate_json(path.read_text())


@pytest.mark.parametrize(
    "path", sorted((FIXTURES / "invalid").glob("*.json")), ids=lambda p: p.stem
)
def test_invalid_fixtures_are_refused(path: Path) -> None:
    with pytest.raises(ValidationError):
        RunComparison.model_validate_json(path.read_text())


def test_there_are_fixtures_of_both_kinds() -> None:
    assert len(list((FIXTURES / "valid").glob("*.json"))) >= 2
    assert len(list((FIXTURES / "invalid").glob("*.json"))) >= 4
