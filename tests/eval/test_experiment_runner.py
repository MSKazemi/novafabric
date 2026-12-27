"""Per-item experiment runner over a stub command (ADR-0120 D2).

Each dataset item becomes one real Run Capsule (existing capture path); the
ADR-0108 provenance facet is written per capsule; exact-match ``code`` scores
are appended to each capsule's ``scores.jsonl``; the finalized record binds the
dataset content hash. Errored items stay in the record but out of the
aggregate. Zero model calls anywhere.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from novafabric.eval.dataset_provenance import read_facets
from novafabric.eval.experiment import Experiment, ExperimentError, ExperimentTarget, TargetKind
from novafabric.eval.experiment_dataset import DatasetItem, load_dataset
from novafabric.eval.experiment_runner import (
    compute_aggregates,
    render_command,
    run_experiment,
)
from novafabric.eval.scores import SCORES_FILENAME, Score, ScoreSource, ScoreValueType, read_scores
from novafabric.runners import _local

_TARGET = ExperimentTarget(kind=TargetKind.AGENT, ref="stub-agent@1.0.0")
_ECHO = [sys.executable, "-c", "print('{input}')"]


def _dataset(tmp_path: Path, rows: list[dict[str, object]]) -> Path:
    path = tmp_path / "items.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def test_render_command_substitutes_placeholders() -> None:
    item = DatasetItem(item_id="i-1", input="hello", expected="world")
    assert render_command(["run", "--q", "{input}", "{item_id}", "{expected}"], item) == [
        "run",
        "--q",
        "hello",
        "i-1",
        "world",
    ]
    # no placeholders -> command unchanged; absent expected -> empty string
    bare = DatasetItem(item_id="i-2", input="x")
    assert render_command(["agent.py", "{expected}"], bare) == ["agent.py", ""]


def test_placeholder_text_inside_an_input_is_not_substituted() -> None:
    """Review eval-adapters-query-20: chained str.replace substituted the reference
    answer into an input that contains the text "{expected}" — leaking the label to
    the system under test."""
    item = DatasetItem(item_id="i-3", input="say {expected} or {item_id}", expected="SECRET")
    (arg,) = render_command(["{input}"], item)
    assert arg == "say {expected} or {item_id}"
    assert "SECRET" not in arg
    assert render_command(["{item_id}:{expected}"], item) == ["i-3:SECRET"]


def test_run_experiment_produces_capsule_scores_and_bound_record(tmp_path: Path) -> None:
    ds = load_dataset(
        _dataset(
            tmp_path,
            [
                {"item_id": "a", "input": "hello", "expected": "hello"},  # pass
                {"item_id": "b", "input": "world", "expected": "nope"},  # fail
            ],
        )
    )
    experiment = run_experiment(ds, _ECHO, target=_TARGET, runs_dir=tmp_path / "runs")

    # finalized, content-addressed, and bound to the pinned dataset hashes
    assert experiment.status == "finalized"
    assert experiment.content_hash is not None
    assert experiment.dataset_ref == ds.dataset_ref
    assert experiment.target == _TARGET

    assert [r.item_id for r in experiment.runs] == ["a", "b"]
    for run in experiment.runs:
        assert run.status.value == "ok"
        capsule_dir = Path(run.capsule_ref)
        assert (capsule_dir / "capsule.yaml").exists()
        # ADR-0108 facet written per item capsule (contamination checks keep working)
        facets = read_facets(capsule_dir)
        assert len(facets) == 1
        assert facets[0].dataset_hash == ds.dataset_ref.dataset_hash
        assert facets[0].split_hash == ds.dataset_ref.split_hash
        # one zero-token code score per item, referenced by id
        scores = read_scores(capsule_dir / SCORES_FILENAME)
        assert len(scores) == 1
        assert scores[0].source is ScoreSource.CODE
        assert run.score_ids == [scores[0].score_id]

    # aggregate: 1 pass / 2 items with a Wilson band
    assert len(experiment.aggregate) == 1
    agg = experiment.aggregate[0]
    assert agg.metric == "exact_match"
    assert agg.reducer == "pass_rate"
    assert agg.value == 0.5
    assert agg.n == 2
    assert agg.wilson is not None


def test_errored_item_recorded_but_excluded_from_aggregate(tmp_path: Path) -> None:
    ds = load_dataset(
        _dataset(
            tmp_path,
            [
                {"item_id": "ok", "input": "hi", "expected": "hi"},
                {"item_id": "boom", "input": "x", "expected": "x"},
            ],
        )
    )
    command = [sys.executable, "-c", "import sys; sys.exit(1) if '{item_id}' == 'boom' else print('{input}')"]
    experiment = run_experiment(ds, command, target=_TARGET, runs_dir=tmp_path / "runs")
    by_id = {r.item_id: r for r in experiment.runs}
    assert by_id["ok"].status.value == "ok"
    assert by_id["boom"].status.value == "error"
    assert by_id["boom"].score_ids == []
    assert experiment.aggregate[0].n == 1  # errored item contributes nothing
    assert experiment.item_counts is not None
    assert experiment.item_counts.model_dump() == {
        "attempted": 2,
        "errored": 1,
        "not_evaluated": 0,
        "scored": 1,
    }
    assert experiment.status == "finalized"  # partial results still finalize


def test_unspawnable_command_is_an_error_item_not_a_crash(tmp_path: Path) -> None:
    ds = load_dataset(_dataset(tmp_path, [{"item_id": "a", "input": "x", "expected": "x"}]))
    experiment = run_experiment(
        ds, ["/nonexistent-binary-adr0120"], target=_TARGET, runs_dir=tmp_path / "runs"
    )
    assert experiment.runs[0].status.value == "error"
    assert experiment.aggregate == []
    assert experiment.status == "finalized"


def test_rerun_mints_a_new_experiment_id(tmp_path: Path) -> None:
    ds = load_dataset(_dataset(tmp_path, [{"item_id": "a", "input": "hi", "expected": "hi"}]))
    first = run_experiment(ds, _ECHO, target=_TARGET, runs_dir=tmp_path / "runs")
    second = run_experiment(ds, _ECHO, target=_TARGET, runs_dir=tmp_path / "runs")
    assert first.experiment_id != second.experiment_id  # D1: a re-run is a new experiment
    assert first.dataset_ref == second.dataset_ref


def test_item_without_expected_gets_no_score(tmp_path: Path) -> None:
    ds = load_dataset(_dataset(tmp_path, [{"item_id": "a", "input": "hi"}]))
    experiment = run_experiment(ds, _ECHO, target=_TARGET, runs_dir=tmp_path / "runs")
    assert experiment.runs[0].status.value == "ok"
    assert experiment.runs[0].score_ids == []
    assert experiment.aggregate == []
    # no aggregate at all, and the record still says one item was never evaluated
    assert experiment.item_counts is not None
    assert experiment.item_counts.not_evaluated == 1
    assert experiment.item_counts.scored == 0


def test_item_counts_must_match_the_runs_and_stay_optional(tmp_path: Path) -> None:
    ds = load_dataset(_dataset(tmp_path, [{"item_id": "a", "input": "hi"}]))
    experiment = run_experiment(ds, _ECHO, target=_TARGET, runs_dir=tmp_path / "runs")
    body = experiment.model_dump(mode="json", exclude_none=True)
    body.update(status="running")
    del body["content_hash"], body["finalized_at"]

    claimed = {"attempted": 1, "errored": 0, "not_evaluated": 0, "scored": 1}
    with pytest.raises(ValueError, match="item_counts"):
        Experiment.model_validate({**body, "item_counts": claimed})

    del body["item_counts"]  # a record written before the field existed
    assert Experiment.model_validate(body).item_counts is None


# ── the recorded stdout the exact-match scorer reads ──────────────────────────


def test_non_utf8_stdout_scores_false_instead_of_aborting_the_experiment(
    tmp_path: Path,
) -> None:
    """Capture stores raw bytes; read_text(encoding='utf-8') raised and lost every item."""
    ds = load_dataset(
        _dataset(
            tmp_path,
            [
                {"item_id": "ok", "input": "hi", "expected": "hi"},
                {"item_id": "bin", "input": "x", "expected": "x"},
            ],
        )
    )
    command = [
        sys.executable,
        "-c",
        "import sys; sys.stdout.buffer.write(b'\\xff\\xfe') "
        "if '{item_id}' == 'bin' else print('{input}')",
    ]
    experiment = run_experiment(ds, command, target=_TARGET, runs_dir=tmp_path / "runs")
    by_id = {r.item_id: r for r in experiment.runs}
    assert by_id["ok"].status.value == "ok"
    assert by_id["bin"].status.value == "ok"
    assert len(by_id["bin"].score_ids) == 1
    bin_scores = read_scores(Path(by_id["bin"].capsule_ref) / SCORES_FILENAME)
    assert [s.value for s in bin_scores] == [False]
    assert experiment.aggregate[0].n == 2
    assert experiment.aggregate[0].value == 0.5
    assert experiment.status == "finalized"


def test_oversized_stdout_is_an_errored_item_not_a_whole_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import novafabric.eval.experiment_runner as runner_mod

    monkeypatch.setattr(runner_mod, "_MAX_SCORED_STDOUT_BYTES", 4)
    ds = load_dataset(_dataset(tmp_path, [{"item_id": "a", "input": "hello", "expected": "hello"}]))
    experiment = run_experiment(ds, _ECHO, target=_TARGET, runs_dir=tmp_path / "runs")
    assert experiment.runs[0].status.value == "error"
    assert experiment.runs[0].score_ids == []
    assert experiment.aggregate == []
    assert experiment.status == "finalized"


def test_stdout_at_the_bound_is_still_scored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import novafabric.eval.experiment_runner as runner_mod

    monkeypatch.setattr(runner_mod, "_MAX_SCORED_STDOUT_BYTES", len(b"hello\n"))
    ds = load_dataset(_dataset(tmp_path, [{"item_id": "a", "input": "hello", "expected": "hello"}]))
    experiment = run_experiment(ds, _ECHO, target=_TARGET, runs_dir=tmp_path / "runs")
    assert experiment.runs[0].status.value == "ok"
    assert experiment.aggregate[0].value == 1.0


def test_capsule_stdout_reader_edges(tmp_path: Path) -> None:
    from novafabric._capsule_fs import CapsuleEntryError
    from novafabric.eval.experiment_runner import _capsule_stdout

    cap = tmp_path / "cap"
    cap.mkdir()
    assert _capsule_stdout(cap) == ""  # no outputs/ at all: empty output
    (cap / "outputs").mkdir()
    assert _capsule_stdout(cap) == ""
    (cap / "outputs" / "stdout.txt").write_bytes(b"caf\xc3\xa9\n")
    assert _capsule_stdout(cap) == "café\n"
    (cap / "outputs" / "stdout.txt").write_bytes(b"\xff")
    assert _capsule_stdout(cap) is None
    (cap / "outputs" / "stdout.txt").unlink()
    (tmp_path / "elsewhere.txt").write_text("hello\n")
    (cap / "outputs" / "stdout.txt").symlink_to(tmp_path / "elsewhere.txt")
    with pytest.raises(CapsuleEntryError):
        _capsule_stdout(cap)


# ── compute_aggregates (pure) ────────────────────────────────────────────────

_DIGEST = "sha256:" + "9" * 64


def _score(name: str, value: bool | float | str, value_type: ScoreValueType) -> Score:
    return Score(
        subject=_DIGEST,
        name=name,
        value=value,
        value_type=value_type,
        source=ScoreSource.CODE,
        evaluator_id="ev",
        eval_card_digest=_DIGEST,
    )


def test_compute_aggregates_boolean_and_numeric() -> None:
    scores = [
        _score("pass", True, ScoreValueType.BOOLEAN),
        _score("pass", False, ScoreValueType.BOOLEAN),
        _score("latency", 2.0, ScoreValueType.NUMERIC),
        _score("latency", 4.0, ScoreValueType.NUMERIC),
        _score("grade", "A", ScoreValueType.CATEGORICAL),  # skipped: no v0 reducer
    ]
    aggregates = {a.metric: a for a in compute_aggregates(scores)}
    assert set(aggregates) == {"pass", "latency"}
    assert aggregates["pass"].reducer == "pass_rate"
    assert aggregates["pass"].value == 0.5
    assert aggregates["pass"].wilson is not None
    assert aggregates["latency"].reducer == "mean"
    assert aggregates["latency"].value == 3.0
    assert aggregates["latency"].wilson is None


def test_compute_aggregates_rejects_mixed_types() -> None:
    scores = [
        _score("m", True, ScoreValueType.BOOLEAN),
        _score("m", 0.5, ScoreValueType.NUMERIC),
    ]
    with pytest.raises(ExperimentError, match="mixes"):
        compute_aggregates(scores)


def test_an_item_with_incomplete_output_is_an_error_not_a_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_local, "OUTPUT_CAP_BYTES", 8)
    ds = load_dataset(_dataset(
        tmp_path, [{"item_id": "a", "input": "one two three", "expected": "one two three"}]
    ))
    experiment = run_experiment(ds, _ECHO, target=_TARGET, runs_dir=tmp_path / "runs")

    (run,) = experiment.runs
    assert (run.status.value, run.score_ids) == ("error", [])


def test_an_item_whose_stderr_alone_is_incomplete_is_still_scored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_local, "OUTPUT_CAP_BYTES", 64)
    ds = load_dataset(_dataset(tmp_path, [{"item_id": "a", "input": "42", "expected": "42"}]))
    noisy = ["sh", "-c", 'yes warning | head -c 500 >&2; echo "$1"', "sh", "{input}"]
    experiment = run_experiment(ds, noisy, target=_TARGET, runs_dir=tmp_path / "runs")

    (run,) = experiment.runs
    assert run.status.value != "error"
    assert len(run.score_ids) == 1
