# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Tests for the Inspect-AI eval-log interop bridge (NF-024, ADR-0108)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from novafabric.eval.inspect_interop import (
    IMPORT_RECORD_PATH,
    INSPECT_MAPPING_VERSION,
    SUPPORTED_LOG_VERSIONS,
    InspectLogError,
    export_inspect_log,
    import_inspect_data,
    import_inspect_log,
)
from novafabric.eval.scores import (
    SCORES_FILENAME,
    ScoreSource,
    ScoreValueType,
    read_scores,
    write_scores,
)

FIXTURES = Path(__file__).parent.parent / "fixtures"
VALID_LOG = FIXTURES / "inspect_log_valid.json"
INVALID_LOG = FIXTURES / "inspect_log_invalid.json"

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


# ── import: success ───────────────────────────────────────────────────────────


def test_import_maps_sample_and_aggregate_scores() -> None:
    result = import_inspect_log(VALID_LOG)
    span = [s for s in result.scores if s.subject_kind == "span"]
    agg = [s for s in result.scores if s.subject_kind == "capsule"]
    # 2 samples × (match + model_graded_qa); custom_struct_scorer is unmappable.
    assert len(span) == 4
    # match: accuracy + stderr; model_graded_qa: accuracy.
    assert len(agg) == 3
    assert {s.name for s in agg} == {"match/accuracy", "match/stderr", "model_graded_qa/accuracy"}


def test_import_value_types_are_honest() -> None:
    result = import_inspect_log(VALID_LOG)
    match = [s for s in result.scores if s.name == "match"]
    assert {s.value for s in match} == {"C", "I"}
    assert all(s.value_type is ScoreValueType.CATEGORICAL for s in match)
    graded = [s for s in result.scores if s.name == "model_graded_qa"]
    assert {s.value for s in graded} == {1.0, 0.5}
    assert all(s.value_type is ScoreValueType.NUMERIC for s in graded)


def test_import_provenance_stamped() -> None:
    result = import_inspect_log(VALID_LOG)
    prov = result.provenance
    assert prov.source == "inspect-ai"
    assert prov.mapping_version == INSPECT_MAPPING_VERSION
    assert prov.log_version == 2
    assert prov.task == "example/hello"
    assert prov.model == "openai/gpt-4o"
    assert prov.dataset_name == "hello-dataset"
    for score in result.scores:
        assert score.evaluator_id.startswith("inspect-ai:")
        assert _SHA256_RE.match(score.subject)
        assert _SHA256_RE.match(score.eval_card_digest)


def test_import_judge_vs_code_source() -> None:
    result = import_inspect_log(VALID_LOG)
    by_name = {(s.name, s.subject_kind): s for s in result.scores}
    assert by_name[("match", "span")].source is ScoreSource.CODE
    assert by_name[("model_graded_qa", "span")].source is ScoreSource.JUDGE


def test_import_same_sample_scores_share_subject() -> None:
    result = import_inspect_log(VALID_LOG)
    span = [s for s in result.scores if s.subject_kind == "span"]
    subjects = {s.subject for s in span}
    assert len(subjects) == 2  # one per sample, shared across scorers


# ── import: honesty (unmapped / omitted) ─────────────────────────────────────


def test_import_unmapped_fields_enumerated_not_dropped() -> None:
    result = import_inspect_log(VALID_LOG)
    # structured scorer value has no Score target → preserved verbatim
    assert result.unmapped["samples[1].scores.custom_struct_scorer.value"] == {
        "precision": 0.4,
        "recall": 0.6,
    }
    # eval-header fields without a native target are preserved
    assert "eval.revision" in result.unmapped
    assert "eval.packages" in result.unmapped
    # review eval-adapters-query-20: a scorer's answer/explanation (model output and
    # judge text) and sample metadata are content — enumerated by name, never copied
    assert "samples[0].scores.model_graded_qa.answer" in result.omitted
    assert "samples[0].metadata" in result.omitted
    assert "samples[0].scores.model_graded_qa" not in result.unmapped
    assert "samples[0].metadata" not in result.unmapped
    assert "Paris" not in result.model_dump_json()


def test_import_content_fields_omitted_by_name() -> None:
    result = import_inspect_log(VALID_LOG)
    assert "samples[0].input" in result.omitted
    assert "samples[0].output" in result.omitted
    assert "samples[1].target" in result.omitted
    # prompt/response bytes are never copied into the result
    dumped = result.model_dump_json()
    assert "capital of France" not in dumped


# ── import: failure ──────────────────────────────────────────────────────────


def test_import_missing_file() -> None:
    with pytest.raises(FileNotFoundError):
        import_inspect_log(FIXTURES / "no-such-inspect-log.json")


def test_import_invalid_log_structure() -> None:
    with pytest.raises(InspectLogError):
        import_inspect_log(INVALID_LOG)


def test_import_not_json(tmp_path: Path) -> None:
    bad = tmp_path / "log.json"
    bad.write_text("not json at all {")
    with pytest.raises(InspectLogError, match="not valid JSON"):
        import_inspect_log(bad)


def test_import_non_object_top_level(tmp_path: Path) -> None:
    bad = tmp_path / "log.json"
    bad.write_text("[1, 2, 3]")
    with pytest.raises(InspectLogError, match="JSON object"):
        import_inspect_log(bad)


def test_import_unsupported_version_named(tmp_path: Path) -> None:
    bad = tmp_path / "log.json"
    bad.write_text(json.dumps({"version": 99, "eval": {"task": "t"}, "samples": []}))
    with pytest.raises(InspectLogError, match="unsupported Inspect log version 99"):
        import_inspect_log(bad)


def test_import_missing_version(tmp_path: Path) -> None:
    bad = tmp_path / "log.json"
    bad.write_text(json.dumps({"eval": {"task": "t"}, "samples": []}))
    with pytest.raises(InspectLogError, match="version"):
        import_inspect_log(bad)


def test_import_boolean_score_value(tmp_path: Path) -> None:
    log = tmp_path / "log.json"
    log.write_text(
        json.dumps(
            {
                "version": 2,
                "eval": {"task": "t"},
                "samples": [{"id": 1, "epoch": 1, "scores": {"passes": {"value": True}}}],
            }
        )
    )
    result = import_inspect_log(log)
    assert len(result.scores) == 1
    assert result.scores[0].value is True
    assert result.scores[0].value_type is ScoreValueType.BOOLEAN


def test_import_samples_not_a_list(tmp_path: Path) -> None:
    bad = tmp_path / "log.json"
    bad.write_text(json.dumps({"version": 2, "eval": {"task": "t"}, "samples": {}}))
    with pytest.raises(InspectLogError, match="'samples' must be a list"):
        import_inspect_log(bad)


def test_import_degenerate_entries_preserved_not_fatal(tmp_path: Path) -> None:
    """Malformed samples/scorer entries land in unmapped instead of crashing."""
    log = tmp_path / "log.json"
    log.write_text(
        json.dumps(
            {
                "version": 2,
                "eval": {"task": "t"},
                "samples": [
                    "not-a-dict",
                    {"id": 1, "epoch": 1, "scores": {"": {"value": 1}}},
                ],
                "results": {
                    "scores": [
                        "not-a-dict",
                        {"name": "", "scorer": "", "metrics": {}},
                        {"name": "m", "scorer": "m", "metrics": "not-a-dict"},
                        {
                            "name": "cat",
                            "scorer": "cat",
                            "metrics": {"verdict": {"name": "verdict", "value": "C"}},
                        },
                    ]
                },
            }
        )
    )
    result = import_inspect_log(log)
    assert result.scores == []
    assert result.unmapped["samples[0]"] == "not-a-dict"
    assert result.unmapped["samples[1].scores."] == {"value": 1}
    assert result.unmapped["results.scores[0]"] == "not-a-dict"
    assert "results.scores[1]" in result.unmapped
    # non-numeric aggregate metric has no capsule-Score target → preserved
    assert "results.scores.cat.metrics.verdict" in result.unmapped


# ── export ───────────────────────────────────────────────────────────────────


def _imported_capsule(tmp_path: Path) -> Path:
    """A capsule populated from the valid fixture (import → write scores + record)."""
    result = import_inspect_log(VALID_LOG)
    cap = tmp_path / "capsule"
    cap.mkdir()
    write_scores(cap / SCORES_FILENAME, result.scores)
    record = cap / IMPORT_RECORD_PATH
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps(result.model_dump(exclude={"scores"}), default=str))
    return cap


def test_export_missing_capsule(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        export_inspect_log(tmp_path / "nope")


def test_export_capsule_without_scores_is_valid_empty_log(tmp_path: Path) -> None:
    cap = tmp_path / "empty-capsule"
    cap.mkdir()
    log = export_inspect_log(cap)
    assert log["version"] == 2
    assert log["samples"] == []
    assert log["results"]["total_samples"] == 0
    assert log["results"]["scores"] == []
    assert log["eval"]["task"] == "novafabric/capsule"


def test_export_groups_scores_into_samples(tmp_path: Path) -> None:
    cap = _imported_capsule(tmp_path)
    log = export_inspect_log(cap)
    assert len(log["samples"]) == 2
    first = log["samples"][0]["scores"]
    assert first["match"]["value"] == "C"
    assert first["model_graded_qa"]["value"] == 1.0
    meta = first["match"]["metadata"]
    assert meta["dev.novafabric.source"] == "code"
    assert _SHA256_RE.match(meta["dev.novafabric.eval_card_digest"])


def test_export_aggregates_numeric_mean(tmp_path: Path) -> None:
    cap = _imported_capsule(tmp_path)
    log = export_inspect_log(cap)
    by_name = {e["name"]: e for e in log["results"]["scores"]}
    # imported capsule-level aggregates come back under their source entry, first
    source = log["results"]["scores"][0]
    assert (source["name"], source["scorer"]) == ("match", "match")
    assert source["metrics"]["accuracy"]["value"] == 0.5
    assert source["metrics"]["stderr"]["value"] == 0.3535
    # the computed ones do not take a source entry's name
    assert len(by_name) == len(log["results"]["scores"])
    assert by_name["model_graded_qa~computed"]["metrics"]["mean"]["value"] == pytest.approx(0.75)
    assert by_name["match~computed"]["metrics"]["count"]["value"] == 2


def test_export_aggregates_boolean_accuracy(tmp_path: Path) -> None:
    from novafabric.eval.scores import Score

    cap = tmp_path / "bool-capsule"
    cap.mkdir()
    digest = "sha256:" + "0" * 64
    scores = [
        Score(
            subject="sha256:" + f"{i}" * 64,
            name="exact_match",
            value=(i == 1),
            value_type=ScoreValueType.BOOLEAN,
            source=ScoreSource.CODE,
            evaluator_id="inspect-ai:exact_match",
            eval_card_digest=digest,
        )
        for i in (1, 2)
    ]
    write_scores(cap / SCORES_FILENAME, scores)
    log = export_inspect_log(cap)
    entry = log["results"]["scores"][0]
    assert entry["metrics"]["accuracy"]["value"] == 0.5


def test_export_ignores_corrupt_import_record(tmp_path: Path) -> None:
    cap = tmp_path / "capsule"
    cap.mkdir()
    record = cap / IMPORT_RECORD_PATH
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{corrupt")
    log = export_inspect_log(cap)
    assert log["eval"]["task"] == "novafabric/capsule"  # falls back to defaults


def test_roundtrip_preserves_header_and_scorer_results(tmp_path: Path) -> None:
    cap = _imported_capsule(tmp_path)
    log = export_inspect_log(cap)
    original = json.loads(VALID_LOG.read_text())
    # Inspect-native header portion restored from the org.inspect record
    assert log["version"] == original["version"]
    assert log["eval"]["task"] == original["eval"]["task"]
    assert log["eval"]["task_id"] == original["eval"]["task_id"]
    assert log["eval"]["run_id"] == original["eval"]["run_id"]
    assert log["eval"]["model"] == original["eval"]["model"]
    assert log["eval"]["dataset"]["name"] == original["eval"]["dataset"]["name"]
    # scorer names and per-sample values survive
    for orig_sample, out_sample in zip(original["samples"], log["samples"]):
        for scorer in ("match", "model_graded_qa"):
            orig_value = orig_sample["scores"][scorer]["value"]
            out_value = out_sample["scores"][scorer]["value"]
            assert out_value == (float(orig_value) if isinstance(orig_value, int) else orig_value)
    # the exported dict is JSON-serializable end to end
    json.dumps(log)


def test_export_reads_a_correction_in_place_of_the_score_it_supersedes(tmp_path: Path) -> None:
    """The -09 residual: the export aggregated a corrected score together with its
    correction (count doubled, mean averaged over both)."""
    cap = _imported_capsule(tmp_path)
    scores = read_scores(cap / SCORES_FILENAME)
    graded = [s for s in scores if s.name == "model_graded_qa"]
    original = graded[0]
    correction = original.model_copy(
        update={"score_id": "01HZZZZZZZZZZZZZZZZZZZZZZC", "value": 0.0, "supersedes": original.score_id}
    )
    write_scores(cap / SCORES_FILENAME, [*scores, correction])
    log = export_inspect_log(cap)
    (entry,) = [r for r in log["results"]["scores"] if r["name"] == "model_graded_qa~computed"]
    effective = [correction, *graded[1:]]
    assert entry["metrics"]["count"]["value"] == len(graded)
    assert entry["metrics"]["mean"]["value"] == pytest.approx(
        sum(float(s.value) for s in effective) / len(effective)
    )


# ── run status and non-finite values ─────────────────────────────────────────


def test_import_keeps_status_and_lists_error_without_its_content() -> None:
    result = import_inspect_data(
        {
            "version": SUPPORTED_LOG_VERSIONS[-1],
            "status": "error",
            "error": {"message": "prompt text"},
            "eval": {},
            "results": {"total_samples": 3, "scores": [{"scorer": "s", "metrics": []}]},
        },
        "log",
    )
    assert result.unmapped["status"] == "error"
    assert result.unmapped["results.total_samples"] == 3
    assert result.unmapped["results.scores[0].metrics"] == []
    assert "error" in result.omitted
    assert "prompt text" not in json.dumps(result.unmapped)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 10**400])
def test_import_unrepresentable_value_is_unmapped_not_a_crash(bad: float) -> None:
    sample = {"id": 1, "scores": {"match": {"value": bad}}}
    result = import_inspect_data(
        {"version": SUPPORTED_LOG_VERSIONS[-1], "eval": {}, "samples": [sample]}, "log"
    )
    assert result.scores == []
    assert "samples[0].scores.match.value" in result.unmapped
    json.dumps(result.unmapped, allow_nan=False)


def test_export_keeps_samples_that_errored_before_scoring_in_the_totals(tmp_path: Path) -> None:
    source = json.loads(VALID_LOG.read_text())
    scored, *_ = source["samples"]
    source["samples"] = [scored] + [
        {"id": f"bad-{n}", "epoch": 1, "error": {"message": "boom"}, "scores": {}}
        for n in range(3)
    ]
    source["results"]["total_samples"] = 4
    source["results"]["completed_samples"] = 1
    log_path = tmp_path / "log.json"
    log_path.write_text(json.dumps(source))
    result = import_inspect_log(log_path)
    cap = tmp_path / "capsule"
    write_scores(_with_record(cap, result.model_dump(exclude={"scores"})), result.scores)

    exported = export_inspect_log(cap)["results"]
    assert exported["total_samples"] == 4  # was 1 of 1: a complete run
    assert exported["completed_samples"] == 1


def _reexport(tmp_path: Path, samples: list[dict[str, object]]) -> list[dict[str, object]]:
    """Import a log holding ``samples`` and return the samples of its JSON export."""
    source = json.loads(VALID_LOG.read_text())
    source["samples"] = samples
    result = import_inspect_data(source, "log")
    cap = tmp_path / "capsule"
    write_scores(_with_record(cap, result.model_dump(exclude={"scores"})), result.scores)
    exported: list[dict[str, object]] = export_inspect_log(cap)["samples"]
    return exported


def test_export_restores_sample_ids_and_epochs(tmp_path: Path) -> None:
    score = {"match": {"value": "C"}}
    exported = _reexport(
        tmp_path,
        [
            {"id": "q-7", "epoch": 1, "scores": score},
            {"id": "q-7", "epoch": 2, "scores": score},
            {"id": 1, "epoch": 1, "scores": score},
        ],
    )
    assert [(s["id"], s["epoch"]) for s in exported] == [("q-7", 1), ("q-7", 2), (1, 1)]


def test_export_numbers_an_unnamed_sample_without_reusing_an_id(tmp_path: Path) -> None:
    score = {"match": {"value": "C"}}
    exported = _reexport(tmp_path, [{"scores": score}, {"id": 1, "epoch": 1, "scores": score}])
    assert [s["id"] for s in exported] == [2, 1]


def test_import_masks_a_secret_in_a_sample_id(tmp_path: Path) -> None:
    key = "AKIA" + "IOSFODNN7EXAMPLE"
    exported = _reexport(
        tmp_path, [{"id": f"run {key}", "epoch": 1, "scores": {"match": {"value": "C"}}}]
    )
    assert key not in json.dumps(exported)
    assert key not in (tmp_path / "capsule" / IMPORT_RECORD_PATH).read_text()


def test_export_ignores_malformed_sample_identities(tmp_path: Path) -> None:
    result = import_inspect_log(VALID_LOG)
    record = result.model_dump(exclude={"scores"})
    record["samples"] = ["x", {"subject": result.samples[0]["subject"], "id": None, "epoch": 1}]
    cap = tmp_path / "capsule"
    write_scores(_with_record(cap, record), result.scores)
    assert [s["id"] for s in export_inspect_log(cap)["samples"]] == [1, 2]


@pytest.mark.parametrize("bad", [True, -1, "4", None])
def test_export_counts_samples_when_the_source_total_is_unusable(
    tmp_path: Path, bad: object
) -> None:
    cap = tmp_path / "capsule"
    _with_record(cap, {"unmapped": {"results.total_samples": bad}})
    assert export_inspect_log(cap)["results"]["total_samples"] == 0


def _with_record(cap: Path, record: dict[str, object]) -> Path:
    """Write ``record`` as the import record of ``cap``; return its score log path."""
    path = cap / IMPORT_RECORD_PATH
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(record, default=str))
    return cap / SCORES_FILENAME


# ── aggregate entries of one scorer (dict-valued scorers, epoch reducers) ────


def _entry(name: str, scorer: str, reducer: str | None, value: float, **more: object) -> dict:
    return {
        "name": name,
        "scorer": scorer,
        "reducer": reducer,
        "metrics": {"accuracy": {"name": "accuracy", "value": value}},
        **more,
    }


#: A dict-valued scorer writes one entry per key, epoch reducers one per reducer.
_SHARED_SCORER = [
    _entry("helpfulness", "rubric", None, 0.9),
    _entry("harmfulness", "rubric", None, 0.1),
    _entry("match", "match", "mean", 0.5),
    _entry("match", "match", "max", 1.0),
]
_TOLD_APART = {
    "rubric[helpfulness]/accuracy": 0.9,
    "rubric[harmfulness]/accuracy": 0.1,
    "match[mean]/accuracy": 0.5,
    "match[max]/accuracy": 1.0,
}


def _log_with(entries: list[dict]) -> dict:
    return {
        "version": 2,
        "eval": {"task": "t", "model": "m/x", "run_id": "r"},
        "results": {"total_samples": 2, "completed_samples": 2, "scores": entries},
        "samples": [],
    }


def _import_into(capsule: Path, log: dict) -> None:
    """What ``nova eval import-inspect`` writes."""
    result = import_inspect_data(log, "log")
    record = capsule / IMPORT_RECORD_PATH
    record.parent.mkdir(parents=True)
    write_scores(capsule / SCORES_FILENAME, result.scores)
    record.write_text(json.dumps(result.model_dump(exclude={"scores"}), default=str))


def test_aggregates_of_one_scorer_can_be_told_apart() -> None:
    result = import_inspect_data(_log_with(_SHARED_SCORER), "log")
    assert {s.name: s.value for s in result.scores} == _TOLD_APART
    assert len(result.scores) == len(_TOLD_APART)


def test_a_scorer_with_one_entry_keeps_its_score_names() -> None:
    result = import_inspect_data(_log_with([_entry("helpfulness", "rubric", "mean", 0.9)]), "log")
    assert [s.name for s in result.scores] == ["rubric/accuracy"]


def test_two_identical_entries_are_still_two_names() -> None:
    twice = [_entry("match", "match", None, 0.5), _entry("match", "match", None, 1.0)]
    result = import_inspect_data(_log_with(twice), "log")
    assert [s.name for s in result.scores] == ["match/accuracy", "match~2/accuracy"]


def test_non_numeric_metrics_of_one_scorer_do_not_replace_each_other() -> None:
    entries = [
        {"name": n, "scorer": "rubric", "metrics": {"verdict": {"value": v}}}
        for n, v in (("tone", "C"), ("facts", "I"))
    ]
    unmapped = import_inspect_data(_log_with(entries), "log").unmapped
    assert unmapped["results.scores.rubric[tone].metrics.verdict"] == {"value": "C"}
    assert unmapped["results.scores.rubric[facts].metrics.verdict"] == {"value": "I"}


def test_other_entry_fields_are_kept_or_named() -> None:
    entry = _entry(
        "match", "match", None, 0.5,
        scored_samples=2, unscored_samples=1,
        params={"template": "the prompt text"}, metadata={"note": "free text"},
    )
    result = import_inspect_data(_log_with([entry]), "log")
    assert result.unmapped["results.scores[0].scored_samples"] == 2
    assert result.unmapped["results.scores[0].unscored_samples"] == 1
    assert "results.scores[0].params" in result.omitted
    assert "results.scores[0].metadata" in result.omitted
    dumped = result.model_dump_json()
    assert "the prompt text" not in dumped and "free text" not in dumped


def test_export_after_import_keeps_name_scorer_and_reducer(tmp_path: Path) -> None:
    entries = [*_SHARED_SCORER, _entry("plain", "plain", None, 0.25, scored_samples=2)]
    _import_into(tmp_path, _log_with(entries))
    exported = export_inspect_log(tmp_path)["results"]["scores"]
    assert [
        (e["name"], e["scorer"], e.get("reducer"), e["metrics"]["accuracy"]["value"])
        for e in exported
    ] == [
        (e["name"], e["scorer"], e["reducer"], e["metrics"]["accuracy"]["value"]) for e in entries
    ]
    assert exported[-1]["scored_samples"] == 2
    again = import_inspect_data(_log_with(exported), "again")
    assert {s.name: s.value for s in again.scores} == {**_TOLD_APART, "plain/accuracy": 0.25}


def test_capsule_scores_of_one_prefix_keep_their_names_over_a_round_trip(tmp_path: Path) -> None:
    """Scores NovaFabric wrote itself export one entry each, named ``scorer/metric``."""
    metrics = ("p50", "p99")
    entries = [_entry(f"latency/{m}", "latency", None, 1.0) for m in metrics]
    for entry, metric in zip(entries, metrics):
        entry["metrics"] = {metric: entry["metrics"].pop("accuracy")}
    result = import_inspect_data(_log_with(entries), "log")
    assert [s.name for s in result.scores] == ["latency/p50", "latency/p99"]


def test_without_an_import_record_each_score_is_its_own_entry(tmp_path: Path) -> None:
    """A sealed capsule takes scores and no record: the score name is all there is."""
    result = import_inspect_data(_log_with(_SHARED_SCORER), "log")
    write_scores(tmp_path / SCORES_FILENAME, result.scores)
    exported = export_inspect_log(tmp_path)["results"]["scores"]
    assert [e["name"] for e in exported] == list(_TOLD_APART)
    assert [e["scorer"] for e in exported] == [n.partition("/")[0] for n in _TOLD_APART]
    assert not [e for e in exported if "reducer" in e]
