"""Indexer tests — capsule-dir scan into derived index rows (ADR-0129 P2)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest

from novafabric.query import QueryIndexError
from novafabric.query.indexer import _opt_num, find_capsule, scan_capsule_dir

CapsuleFactory = Callable[..., Path]
RecordFactory = Callable[..., dict[str, Any]]


def test_missing_dir_is_clear_error(tmp_path: Path) -> None:
    with pytest.raises(QueryIndexError, match="not found"):
        scan_capsule_dir(tmp_path / "nope")


def test_empty_dir_yields_no_rows(capsule_dir: Path) -> None:
    rows = scan_capsule_dir(capsule_dir)
    assert rows.capsule_count == 0
    assert rows.calls == []
    assert rows.scores == []


def test_non_capsule_entries_ignored(capsule_dir: Path) -> None:
    (capsule_dir / "not-a-capsule").mkdir()
    (capsule_dir / "loose-file.txt").write_text("x")
    rows = scan_capsule_dir(capsule_dir)
    assert rows.capsule_count == 0


def test_model_call_extraction(
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    model_call: RecordFactory,
    score: RecordFactory,
) -> None:
    make_capsule(
        "run-a",
        metadata={"asset": "summarizer", "tag": "nightly"},
        manifest_extra={"deployment_environment": "production", "variant": "treatment"},
        model_calls=[
            model_call(model="m1", cost=0.02, prompt_tokens=10, completion_tokens=5,
                       duration_ms=100, log_level="warn"),
        ],
        scores=[score("faithfulness", 0.9)],
    )
    rows = scan_capsule_dir(capsule_dir)
    assert rows.capsule_count == 1
    (call,) = rows.calls
    assert call.run_id == "run-a"
    assert call.status == "success"
    assert call.asset == "summarizer"
    assert call.tag == "nightly"
    assert call.deployment_environment == "production"
    assert call.variant == "treatment"
    assert call.model == "m1"
    assert call.model_id == "m1"
    assert call.cost == 0.02
    assert call.prompt_tokens == 10
    assert call.completion_tokens == 5
    assert call.total_tokens == 15
    assert call.latency == 100
    assert call.log_level == "warn"
    (score_row,) = rows.scores
    assert score_row.name == "faithfulness"
    assert score_row.value == 0.9
    assert score_row.asset == "summarizer"
    assert score_row.model is None


def test_zero_call_capsule_gets_synthetic_row(
    make_capsule: CapsuleFactory, capsule_dir: Path
) -> None:
    make_capsule("run-empty", status="failure", model_calls=[])
    rows = scan_capsule_dir(capsule_dir)
    (call,) = rows.calls
    assert call.run_id == "run-empty"
    assert call.status == "failure"
    assert call.model is None
    assert call.cost is None
    assert call.log_level == "info"  # ADR-0127 absent ⇒ info


def test_log_level_defaults_to_info(
    make_capsule: CapsuleFactory, capsule_dir: Path, model_call: RecordFactory
) -> None:
    make_capsule("run-b", model_calls=[model_call()])
    rows = scan_capsule_dir(capsule_dir)
    assert rows.calls[0].log_level == "info"


def test_json_manifest_supported(
    make_capsule: CapsuleFactory, capsule_dir: Path, model_call: RecordFactory
) -> None:
    make_capsule("run-json", manifest_format="json", model_calls=[model_call()])
    rows = scan_capsule_dir(capsule_dir)
    assert rows.capsule_count == 1
    assert rows.calls[0].run_id == "run-json"


def test_variant_block_form(make_capsule: CapsuleFactory, capsule_dir: Path) -> None:
    make_capsule(
        "run-v",
        manifest_extra={"variant": {"experiment": "exp-1", "name": "control"}},
        model_calls=[],
    )
    rows = scan_capsule_dir(capsule_dir)
    assert rows.calls[0].variant == "control"


def test_variant_adr0116_canonical_block(
    make_capsule: CapsuleFactory, capsule_dir: Path
) -> None:
    """The ADR-0116 block's variant_id is the queryable dimension."""
    make_capsule(
        "run-v116",
        manifest_extra={
            "variant": {
                "experiment_id": "exp_2026Q3_system_prompt",
                "variant_id": "concise-v3",
                "variant_label": "concise-system-prompt",
                "assignment_source": "launchdarkly",
            }
        },
        model_calls=[],
    )
    rows = scan_capsule_dir(capsule_dir)
    assert rows.calls[0].variant == "concise-v3"


def test_variant_absent_stays_none(make_capsule: CapsuleFactory, capsule_dir: Path) -> None:
    """Absence changes nothing: no block, no metadata label ⇒ None, never synthesized."""
    make_capsule("run-nv", model_calls=[])
    rows = scan_capsule_dir(capsule_dir)
    assert rows.calls[0].variant is None


def test_boolean_score_becomes_binary(
    make_capsule: CapsuleFactory, capsule_dir: Path, score: RecordFactory
) -> None:
    make_capsule(
        "run-s",
        scores=[
            score("passed", True, value_type="boolean"),
            score("label", "good", value_type="categorical"),  # skipped
        ],
    )
    rows = scan_capsule_dir(capsule_dir)
    (score_row,) = rows.scores  # categorical skipped
    assert score_row.name == "passed"
    assert score_row.value == 1.0


def test_missing_cost_is_null_not_zero(
    make_capsule: CapsuleFactory, capsule_dir: Path, model_call: RecordFactory
) -> None:
    make_capsule("run-nc", model_calls=[model_call(cost=None)])
    rows = scan_capsule_dir(capsule_dir)
    assert rows.calls[0].cost is None


@pytest.mark.parametrize(
    "bad", [float("nan"), float("inf"), float("-inf"), 10**400],
    ids=["nan", "inf", "-inf", "int-overflows-float"],
)
def test_opt_num_refuses_non_finite_values(bad: object) -> None:
    assert _opt_num(bad) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, 0.0), (3, 3.0), (0.25, 0.25), (-1.5, -1.5), (1e308, 1e308)],
)
def test_opt_num_keeps_finite_numbers(value: float, expected: float) -> None:
    result = _opt_num(value)
    assert isinstance(result, float)
    assert result == expected


@pytest.mark.parametrize("value", [None, True, False, "0.1", [1.0]])
def test_opt_num_refuses_non_numbers(value: object) -> None:
    assert _opt_num(value) is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_metrics_in_a_capsule_are_absent(
    make_capsule: CapsuleFactory, capsule_dir: Path, model_call: RecordFactory, bad: float
) -> None:
    # json.dumps writes NaN/Infinity and json.loads reads them back.
    record = model_call(cost=bad, duration_ms=None, prompt_tokens=None, completion_tokens=7)
    record["duration_ms"] = bad
    record["gen_ai.usage.input_tokens"] = bad
    make_capsule("run-nf", model_calls=[record])
    (call,) = scan_capsule_dir(capsule_dir).calls
    assert call.cost is None
    assert call.cost_currency is None  # no amount, so no currency either
    assert call.latency is None
    assert call.prompt_tokens is None
    assert call.completion_tokens == 7.0
    assert call.total_tokens is None  # part of a call's tokens is not its total


def _assert_left_out(capsule_dir: Path, capsule_id: str, reason: str) -> None:
    rows = scan_capsule_dir(capsule_dir)
    assert rows.capsule_count == 0
    assert rows.calls == []
    assert [u.capsule_id for u in rows.unusable] == [capsule_id]
    assert reason in rows.unusable[0].reason


def test_corrupt_manifest_is_left_out_and_named(capsule_dir: Path) -> None:
    bad = capsule_dir / "run-bad"
    bad.mkdir()
    (bad / "capsule.json").write_text("{not json")
    _assert_left_out(capsule_dir, "run-bad", "unreadable")


def test_manifest_missing_created_at_is_left_out_and_named(capsule_dir: Path) -> None:
    bad = capsule_dir / "run-bad"
    bad.mkdir()
    (bad / "capsule.json").write_text(json.dumps({"run_id": "run-bad"}))
    _assert_left_out(capsule_dir, "run-bad", "created_at")


def test_corrupt_model_call_line_leaves_the_capsule_out(
    make_capsule: CapsuleFactory, capsule_dir: Path
) -> None:
    capsule = make_capsule("run-c")
    (capsule / "model-calls.jsonl").write_text("{broken\n")
    _assert_left_out(capsule_dir, "run-c", "model-call")


def test_scan_is_read_only(
    make_capsule: CapsuleFactory,
    capsule_dir: Path,
    model_call: RecordFactory,
    score: RecordFactory,
) -> None:
    make_capsule("run-ro", model_calls=[model_call()], scores=[score("m", 1.0)])
    before = sorted(p.relative_to(capsule_dir) for p in capsule_dir.rglob("*"))
    mtimes = {p: p.stat().st_mtime_ns for p in capsule_dir.rglob("*") if p.is_file()}
    scan_capsule_dir(capsule_dir)
    after = sorted(p.relative_to(capsule_dir) for p in capsule_dir.rglob("*"))
    assert before == after
    assert mtimes == {p: p.stat().st_mtime_ns for p in capsule_dir.rglob("*") if p.is_file()}


# ── find_capsule — one definition of "what is a capsule", shared ──────────


def test_find_capsule_locates_a_run(make_capsule: CapsuleFactory, capsule_dir: Path) -> None:
    make_capsule("run-one")
    expected = make_capsule("run-two")
    assert find_capsule(capsule_dir, "run-two") == expected


def test_find_capsule_prefers_the_manifest_run_id_over_the_directory_name(
    make_capsule: CapsuleFactory, capsule_dir: Path
) -> None:
    """The directory name is only the fallback the scanner already uses."""
    capsule = make_capsule("dir-name", manifest_extra={"run_id": "real-run-id"})
    assert find_capsule(capsule_dir, "real-run-id") == capsule
    assert find_capsule(capsule_dir, "dir-name") is None


def test_find_capsule_ignores_a_directory_without_a_manifest(
    make_capsule: CapsuleFactory, capsule_dir: Path
) -> None:
    make_capsule("run-real")
    (capsule_dir / "run-fake").mkdir()
    assert find_capsule(capsule_dir, "run-fake") is None


def test_find_capsule_returns_none_for_an_unknown_run(
    make_capsule: CapsuleFactory, capsule_dir: Path
) -> None:
    make_capsule("run-real")
    assert find_capsule(capsule_dir, "run-missing") is None


def test_find_capsule_fails_closed_on_a_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(QueryIndexError, match="capsule directory not found"):
        find_capsule(tmp_path / "nope", "run-x")


def test_a_score_correction_replaces_the_original(
    make_capsule: CapsuleFactory, capsule_dir: Path, score: RecordFactory
) -> None:
    """Review eval-adapters-query-09: original + correction were both indexed."""
    original = score("faithfulness", 0.1) | {"score_id": "01HZZZZZZZZZZZZZZZZZZZZZZA"}
    correction = score("faithfulness", 0.9) | {
        "score_id": "01HZZZZZZZZZZZZZZZZZZZZZZB",
        "supersedes": "01HZZZZZZZZZZZZZZZZZZZZZZA",
    }
    make_capsule("run-corr", scores=[original, correction])
    rows = scan_capsule_dir(capsule_dir)
    assert [(r.name, r.value) for r in rows.scores] == [("faithfulness", 0.9)]


def test_the_indexer_schema_version_was_bumped_for_corrections() -> None:
    """Warm caches built before corrections applied must be discarded."""
    from novafabric.query.cache import INDEXER_SCHEMA_VERSION

    assert INDEXER_SCHEMA_VERSION >= 4
