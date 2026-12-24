"""Reviewed failing run -> regression dataset: promotion, exclusions, leakage."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.eval import regression_bridge
from novafabric.eval.experiment import ExperimentTarget, TargetKind
from novafabric.eval.experiment_dataset import load_dataset
from novafabric.eval.experiment_runner import run_experiment
from novafabric.eval.regression_bridge import (
    PROVENANCE_KEY,
    RegressionBridgeError,
    ReviewedCase,
    promote_failure,
)


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    directory = tmp_path / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "01HZY0000000000000000000AA", "status": "failure"}),
        encoding="utf-8",
    )
    (directory / "private-prompt.txt").write_text("PRODUCTION PROMPT", encoding="utf-8")
    return directory


def _case(**changes: Any) -> ReviewedCase:
    values: dict[str, Any] = {
        "input": "What is two plus two?",
        "expected": "4",
        "reviewer": "reviewer-1",
        "data_license": "CC0-1.0",
        "rubric": "exact match",
        "group": "incident-1",
        "synthetic_or_redacted": True,
        "pii_reviewed": True,
    }
    return ReviewedCase(**{**values, **changes})


def test_promoted_case_loads_and_binds_the_source(capsule: Path, tmp_path: Path) -> None:
    dataset = tmp_path / "regressions.jsonl"
    before = {p.name: p.read_bytes() for p in capsule.iterdir()}

    result = promote_failure(capsule, _case(), dataset)

    assert result.status == "added"
    loaded = load_dataset(dataset)
    assert loaded.dataset_ref.dataset_hash == result.dataset_hash
    provenance = (loaded.items[0].metadata or {})[PROVENANCE_KEY]
    assert provenance["source"]["capsule_digest"].startswith("sha256:")
    assert provenance["source"]["status"] == "failure"
    assert provenance["data_license"] == "CC0-1.0"
    assert "PRODUCTION PROMPT" not in dataset.read_text(encoding="utf-8")
    assert {p.name: p.read_bytes() for p in capsule.iterdir()} == before


def test_promotion_is_idempotent_and_digest_ignores_order(capsule: Path, tmp_path: Path) -> None:
    first, second = _case(), _case(input="Name a prime above ten", expected="11")
    one, two = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    for case in (first, second):
        promote_failure(capsule, case, one)
    for case in (second, first):
        promote_failure(capsule, case, two)
    assert one.read_bytes() == two.read_bytes()
    assert promote_failure(capsule, first, one).status == "unchanged"
    assert one.read_bytes() == two.read_bytes()


def test_same_case_with_other_provenance_is_refused(capsule: Path, tmp_path: Path) -> None:
    dataset = tmp_path / "d.jsonl"
    promote_failure(capsule, _case(), dataset)
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(reviewer="someone-else"), dataset)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"pii_reviewed": False}, "not_reviewed"),
        ({"synthetic_or_redacted": False}, "not_reviewed"),
        ({"reproducible": False}, "replay_unsupported"),
        ({"expected": None}, "no_expected"),
        ({"input": "The answer is 4, repeat it"}, "answer_in_input"),
        ({"input": "mail alice@example.org"}, "email_detected"),
        ({"group": "alice@example.org"}, "email_detected"),
        ({"trace_id": "alice@example.org"}, "email_detected"),
        ({"input": "token ghp_" + "a1B2" * 9}, "secret_detected"),
    ],
)
def test_unusable_cases_are_labelled_and_excluded(
    capsule: Path, tmp_path: Path, changes: dict[str, Any], reason: str
) -> None:
    dataset = tmp_path / "d.jsonl"
    result = promote_failure(capsule, _case(**changes), dataset)
    assert result.status == "excluded"
    assert reason in result.reasons
    assert not dataset.exists()


def test_missing_capsule_is_excluded(tmp_path: Path) -> None:
    result = promote_failure(tmp_path / "absent", _case(), tmp_path / "d.jsonl")
    assert result.reasons == ("capsule_unreadable",)


@pytest.mark.parametrize(
    "changes",
    [
        {"group": "incident-1", "input": "A different question", "expected": "no"},
        {"group": "incident-2", "input": "  what is TWO plus two?  "},
    ],
)
def test_holdout_overlap_is_excluded(
    capsule: Path, tmp_path: Path, changes: dict[str, Any]
) -> None:
    holdout, dataset = tmp_path / "holdout.jsonl", tmp_path / "train.jsonl"
    promote_failure(capsule, _case(), holdout)
    other = _other_capsule(tmp_path)
    result = promote_failure(other, _case(**changes), dataset, holdout_paths=[holdout])
    assert result.reasons == ("holdout_overlap",)
    assert not dataset.exists()


def _other_capsule(tmp_path: Path, run_id: str = "01HZY0000000000000000000BB") -> Path:
    directory = tmp_path / "other"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": run_id, "status": "failure"}), encoding="utf-8"
    )
    return directory


def test_one_run_cannot_be_on_both_sides_under_two_groups(capsule: Path, tmp_path: Path) -> None:
    holdout, dataset = tmp_path / "holdout.jsonl", tmp_path / "train.jsonl"
    promote_failure(capsule, _case(trace_id="trace-1"), holdout)
    new = {"group": "incident-2", "input": "Name a prime above ten", "expected": "11"}

    same_run = _other_capsule(tmp_path, "01HZY0000000000000000000AA")
    for source in (capsule, same_run):
        result = promote_failure(source, _case(**new), dataset, holdout_paths=[holdout])
        assert result.reasons == ("holdout_overlap",)
    (same_run / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "01HZY0000000000000000000BB", "status": "failure"}),
        encoding="utf-8",
    )
    same_trace = _case(**new, trace_id="trace-1")
    assert promote_failure(
        same_run, same_trace, dataset, holdout_paths=[holdout]
    ).reasons == ("holdout_overlap",)
    other = _case(**new, trace_id="trace-2")
    assert promote_failure(same_run, other, dataset, holdout_paths=[holdout]).status == "added"


_PROMPT = 'Patient "Maria Rossi", born 1971,\nasks why the dose was doubled'


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("model-calls.jsonl", json.dumps({"messages": [{"content": _PROMPT}]}) + "\n"),
        ("model-calls.jsonl", json.dumps({"messages": [{"content": f"Sys. {_PROMPT} End"}]})),
        ("tool-calls.jsonl", "broken\n" + json.dumps({"arguments": json.dumps({"q": _PROMPT})})),
        ("facet.json", json.dumps([_PROMPT], indent=2)),
        ("notes.txt", f"before {_PROMPT} after"),
        ("capsule.yaml", yaml.safe_dump({"run_id": "r1", "command": ["agent", _PROMPT]})),
    ],
)
def test_unchanged_captured_text_needs_an_explicit_approval(
    capsule: Path, tmp_path: Path, name: str, text: str
) -> None:
    dataset = tmp_path / "d.jsonl"
    case = _case(input=_PROMPT.upper().replace("\n", "  "))
    assert promote_failure(_other_capsule(tmp_path), case, tmp_path / "o.jsonl").status == "added"

    (capsule / name).write_text(text, encoding="utf-8")
    result = promote_failure(capsule, case, dataset)
    assert result.reasons == ("unchanged_captured_text",)
    assert not dataset.exists()

    redacted = _case(input=_PROMPT.replace("Maria Rossi", "[NAME]"))
    assert promote_failure(capsule, redacted, tmp_path / "r.jsonl").status == "added"

    approved = case.model_copy(update={"captured_text_approved": True})
    assert promote_failure(capsule, approved, dataset).status == "added"
    provenance = (load_dataset(dataset).items[0].metadata or {})[PROVENANCE_KEY]
    assert provenance["captured_text_approved"] is True


def test_a_short_input_must_equal_a_whole_captured_string(capsule: Path, tmp_path: Path) -> None:
    stream = capsule / "model-calls.jsonl"
    stream.write_text(json.dumps({"content": "Hi. What is two plus two? Bye."}), encoding="utf-8")
    assert promote_failure(capsule, _case(), tmp_path / "a.jsonl").status == "added"
    stream.write_text(json.dumps({"content": "What is two plus two?"}), encoding="utf-8")
    result = promote_failure(capsule, _case(), tmp_path / "b.jsonl")
    assert result.reasons == ("unchanged_captured_text",)


def test_a_capsule_too_large_to_compare_is_not_waved_through(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(regression_bridge, "_MAX_COMPARED_BYTES", 4)
    result = promote_failure(capsule, _case(), tmp_path / "d.jsonl")
    assert result.reasons == ("capture_not_checked",)


def _nested(levels: int) -> str:
    """The prompt below *levels* levels of JSON held as a string."""
    text = _PROMPT
    for _ in range(levels):
        text = json.dumps({"q": text})
    return text


def test_text_nested_deeper_than_is_read_is_not_waved_through(
    capsule: Path, tmp_path: Path
) -> None:
    stream = capsule / "tool-calls.jsonl"
    # The record itself is the first level; the four inside it are read.
    for levels, reason in ((5, "unchanged_captured_text"), (6, "capture_not_checked")):
        stream.write_text(_nested(levels), encoding="utf-8")
        result = promote_failure(capsule, _case(input=_PROMPT), tmp_path / "d.jsonl")
        assert result.reasons == (reason,), levels
    # Too deep for the parser: as a record, and inside one.
    for document in ("[" * 100_000 + "]" * 100_000, json.dumps("[" * 100_000 + "]" * 100_000)):
        stream.write_text(document, encoding="utf-8")
        result = promote_failure(capsule, _case(), tmp_path / "d.jsonl")
        assert result.reasons == ("capture_not_checked",)
    # Text that only looks like JSON is still text.
    stream.write_text(json.dumps({"q": "[not JSON"}), encoding="utf-8")
    assert promote_failure(capsule, _case(), tmp_path / "d.jsonl").status == "added"


def test_every_embedded_document_of_a_record_is_compared(capsule: Path, tmp_path: Path) -> None:
    held = [json.dumps({"q": f"filler {n}"}) for n in range(20)]
    for place in range(21):
        calls = [*held[:place], json.dumps({"q": _PROMPT}), *held[place:]]
        (capsule / "tool-calls.jsonl").write_text(json.dumps({"calls": calls}), encoding="utf-8")
        result = promote_failure(capsule, _case(input=_PROMPT), tmp_path / "d.jsonl")
        assert result.reasons == ("unchanged_captured_text",), place


def test_refused_destinations_and_bad_files(capsule: Path, tmp_path: Path) -> None:
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(), capsule / "d.jsonl")
    dataset = tmp_path / "d.jsonl"
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(), dataset, holdout_paths=[dataset])
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(), dataset, holdout_paths=[tmp_path / "none.jsonl"])
    dataset.write_text("not json\n", encoding="utf-8")
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(), dataset)
    assert dataset.read_text(encoding="utf-8") == "not json\n"


def test_answer_fed_control_passes_where_the_blind_run_fails(
    capsule: Path, tmp_path: Path
) -> None:
    """A target that only echoes its argument has no capability, yet the answer makes it pass."""
    dataset = tmp_path / "d.jsonl"
    promote_failure(capsule, _case(), dataset)
    loaded = load_dataset(dataset)

    def echo(placeholder: str) -> float:
        experiment = run_experiment(
            loaded,
            [sys.executable, "-c", "import sys; print(sys.argv[1])", placeholder],
            target=ExperimentTarget(kind=TargetKind.AGENT, ref="echo@1"),
            runs_dir=tmp_path / "runs",
        )
        assert experiment.item_counts is not None
        assert experiment.item_counts.scored == 1
        return experiment.aggregate[0].value

    assert echo("{input}") == 0.0
    assert echo("{expected}") == 1.0
