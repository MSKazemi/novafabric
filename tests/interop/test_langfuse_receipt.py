"""The detached receipt of a Langfuse score import, built and checked with no Langfuse."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.scores import Score, ScoreSource, append_score, read_scores
from novafabric.interop.langfuse_receipt import (
    LangfuseEvalReceipt,
    LangfuseReceiptError,
    build_langfuse_receipt,
    check_langfuse_receipt,
)
from novafabric.interop.langfuse_scores import (
    EvaluatorBinding,
    import_langfuse_scores,
    read_langfuse_scores,
)

REPO = Path(__file__).resolve().parents[2]
CARD = "sha256:" + "c" * 64
CALL = "sha256:" + "a" * 64
RUN_ID = "01HZY0000000000000000000AA"
EVALUATORS = {
    ("helpful", "ANNOTATION"): EvaluatorBinding("reviewers", CARD),
    ("passed", "EVAL"): EvaluatorBinding("llm-judge", CARD, source=ScoreSource.JUDGE),
    ("tone", "API"): EvaluatorBinding(
        "tone-check", CARD, source=ScoreSource.CODE, categories=frozenset({"polite"})
    ),
}


def _record(score_id: str, name: str, source: str, **over: Any) -> dict[str, Any]:
    return {
        "id": score_id,
        "name": name,
        "source": source,
        "dataType": "NUMERIC",
        "value": 0.25,
        "timestamp": "2026-01-02T03:04:05.000Z",
        "traceId": "tr-1",
        **over,
    }


# A human score, an LLM judge, a code check on one call, and a dataset-run score.
RECORDS = [
    _record("human", "helpful", "ANNOTATION", comment="SECRET-TEXT"),
    _record("judge", "passed", "EVAL", dataType="BOOLEAN", value=False),
    _record("code", "tone", "API", dataType="CATEGORICAL", value="polite", observationId="obs-1"),
    _record("on-dataset", "helpful", "ANNOTATION", traceId=None, datasetRunId="run-9"),
]


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    directory = tmp_path / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": RUN_ID, "status": "success"}), encoding="utf-8"
    )
    (directory / "tool-calls.jsonl").write_text(
        json.dumps({"extensions": {"io.novafabric.result_digest": CALL}}) + "\n",
        encoding="utf-8",
    )
    return directory


@pytest.fixture
def export(tmp_path: Path) -> Path:
    path = tmp_path / "scores.json"
    path.write_text(json.dumps(RECORDS), encoding="utf-8")
    return path


def _bindings(capsule: Path) -> dict[str, Any]:
    return {
        "subjects": {
            ("trace", "tr-1"): annotation_subject_digest(capsule),
            ("observation", "obs-1"): CALL,
        },
        "evaluators": EVALUATORS,
    }


def _import(capsule: Path, export: Path) -> None:
    import_langfuse_scores(capsule, read_langfuse_scores(export, **_bindings(capsule)))


def _build(capsule: Path, export: Path) -> LangfuseEvalReceipt:
    return build_langfuse_receipt(capsule, export, **_bindings(capsule))


def _statuses(receipt: LangfuseEvalReceipt) -> dict[str, str]:
    return {str(e.score.external_ref).removeprefix("langfuse:"): e.status for e in receipt.scores}


def _log(capsule: Path) -> list[Score]:
    return read_scores(capsule / "scores.jsonl")


def _rewrite(capsule: Path, scores: list[Score]) -> None:
    (capsule / "scores.jsonl").write_text(
        "".join(s.model_dump_json(exclude_none=True) + "\n" for s in scores), encoding="utf-8"
    )


def _files(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}


def test_the_receipt_links_each_score_to_its_digest_source_and_capsule(
    capsule: Path, export: Path
) -> None:
    _import(capsule, export)
    before = _files(capsule)

    receipt = _build(capsule, export)

    assert _files(capsule) == before  # building writes nothing
    assert receipt.grade == "imported_unverified"
    assert (receipt.capsule_run_id, receipt.capsule_digest) == (
        RUN_ID, annotation_subject_digest(capsule))
    assert receipt.source_digest.startswith("sha256:")
    assert _statuses(receipt) == {"human": "recorded", "judge": "recorded", "code": "recorded"}
    assert [e.score for e in receipt.scores] == _log(capsule)
    assert [(e.score.value, e.score.source, e.score.subject_kind) for e in receipt.scores] == [
        (0.25, ScoreSource.HUMAN, "capsule"),
        (False, ScoreSource.JUDGE, "capsule"),
        ("polite", ScoreSource.CODE, "span"),
    ]
    assert len({e.score_digest for e in receipt.scores}) == 3
    # A score about a dataset run is named as not mapped, never attached to the capsule.
    assert [(u.langfuse_id, u.reason) for u in receipt.unmapped] == [
        ("on-dataset", "unsupported_target")]
    assert "SECRET-TEXT" not in receipt.model_dump_json()


def test_it_is_checked_offline_from_its_saved_text(capsule: Path, export: Path) -> None:
    _import(capsule, export)
    saved = _build(capsule, export).model_dump_json()
    loaded = LangfuseEvalReceipt.model_validate_json(saved)
    assert loaded.model_dump_json() == _build(capsule, export).model_dump_json()

    check = check_langfuse_receipt(loaded, capsule, export)
    assert (check.ok, check.capsule_matches, check.source_matches, check.changed) == (
        True, True, True, ())
    assert check.all_recorded
    assert check_langfuse_receipt(loaded, capsule).source_matches is None


def test_a_score_that_was_never_imported_is_missing_not_recorded(
    capsule: Path, export: Path
) -> None:
    receipt = _build(capsule, export)
    assert set(_statuses(receipt).values()) == {"missing"}
    assert not (capsule / "scores.jsonl").exists()


def test_an_unchanged_receipt_of_scores_that_were_never_recorded_is_not_ok(
    capsule: Path, export: Path
) -> None:
    check = check_langfuse_receipt(_build(capsule, export), capsule, export)

    assert (check.capsule_matches, check.source_matches, check.changed) == (True, True, ())
    assert (check.all_recorded, check.ok) == (False, False)


def test_a_receipt_with_no_score_is_not_ok(capsule: Path, export: Path) -> None:
    export.write_text(json.dumps(RECORDS[-1:]), encoding="utf-8")  # the dataset-run score only
    receipt = _build(capsule, export)
    assert receipt.scores == ()

    check = check_langfuse_receipt(receipt, capsule, export)

    assert (check.changed, check.all_recorded, check.ok) == ((), False, False)


def test_a_score_log_line_that_is_no_score_is_refused(capsule: Path, export: Path) -> None:
    _import(capsule, export)
    receipt = _build(capsule, export)
    with (capsule / "scores.jsonl").open("a", encoding="utf-8") as log:
        log.write('{"not": "a score"}\n')

    with pytest.raises(LangfuseReceiptError, match="invalid Score record"):
        _build(capsule, export)
    with pytest.raises(LangfuseReceiptError, match="invalid Score record"):
        check_langfuse_receipt(receipt, capsule)


def test_a_value_changed_in_the_score_log_fails_the_check(capsule: Path, export: Path) -> None:
    _import(capsule, export)
    receipt = _build(capsule, export)
    human, *rest = _log(capsule)
    _rewrite(capsule, [human.model_copy(update={"value": 1.0}), *rest])

    check = check_langfuse_receipt(receipt, capsule)

    assert (check.ok, check.changed) == (False, (human.score_id,))
    assert _statuses(_build(capsule, export))["human"] == "differs"


def test_a_value_changed_in_the_receipt_fails_the_check(capsule: Path, export: Path) -> None:
    _import(capsule, export)
    document = json.loads(_build(capsule, export).model_dump_json())
    document["scores"][0]["score"]["value"] = 1.0
    forged = LangfuseEvalReceipt.model_validate_json(json.dumps(document))
    assert check_langfuse_receipt(forged, capsule).changed == (forged.scores[0].score.score_id,)


def test_a_score_removed_from_the_log_fails_the_check(capsule: Path, export: Path) -> None:
    _import(capsule, export)
    receipt = _build(capsule, export)
    human, *rest = _log(capsule)
    _rewrite(capsule, rest)
    assert check_langfuse_receipt(receipt, capsule).changed == (human.score_id,)


def test_a_corrected_score_is_superseded_and_two_bodies_of_one_id_are_ambiguous(
    capsule: Path, export: Path
) -> None:
    _import(capsule, export)
    human, judge, _ = _log(capsule)
    append_score(
        capsule / "scores.jsonl",
        human.model_copy(update={"score_id": "0" * 26, "value": 0.75,
                                 "supersedes": human.score_id}),
    )
    append_score(capsule / "scores.jsonl", judge.model_copy(update={"value": True}))

    assert _statuses(_build(capsule, export)) == {
        "human": "superseded", "judge": "ambiguous", "code": "recorded"}


def test_another_capsule_or_another_file_does_not_match(capsule: Path, export: Path) -> None:
    _import(capsule, export)
    receipt = _build(capsule, export)
    export.write_text(json.dumps(RECORDS[:1]), encoding="utf-8")
    assert check_langfuse_receipt(receipt, capsule, export).source_matches is False
    (capsule / "tool-calls.jsonl").write_text("{}\n", encoding="utf-8")
    check = check_langfuse_receipt(receipt, capsule)
    assert (check.ok, check.capsule_matches) == (False, False)


def test_a_broken_seal_or_no_capsule_is_refused(
    capsule: Path, export: Path, tmp_path: Path
) -> None:
    bindings = _bindings(capsule)
    with pytest.raises(LangfuseReceiptError):
        build_langfuse_receipt(tmp_path / "nowhere", export, **bindings)
    (capsule / ".seal").mkdir()
    (capsule / ".seal" / "manifest.dsse").write_text("not a seal", encoding="utf-8")
    with pytest.raises(LangfuseReceiptError, match="seal"):
        build_langfuse_receipt(capsule, export, **bindings)


def test_the_receipt_schema_holds_the_score_schema_as_published() -> None:
    """A packaged schema may not reference another file, so the Score schema is copied in."""
    def load(name: str) -> Any:
        return json.loads((REPO / "schemas" / name).read_text(encoding="utf-8"))

    receipt = load("langfuse-eval-receipt-v0.schema.json")
    score = load("score-v1.schema.json")
    for key in ("$schema", "$id", "$comment"):
        del score[key]
    assert receipt["$defs"]["score"] == score
    item = receipt["properties"]["scores"]["items"]
    assert item["properties"]["score"] == {"$ref": "#/$defs/score"}


def test_the_written_schema_describes_a_real_receipt(capsule: Path, export: Path) -> None:
    def load(name: str) -> Any:
        return json.loads((REPO / "schemas" / name).read_text(encoding="utf-8"))

    schema = load("langfuse-eval-receipt-v0.schema.json")
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for imported in (False, True):
        if imported:
            _import(capsule, export)
        document = json.loads(_build(capsule, export).model_dump_json())
        assert list(validator.iter_errors(document)) == []
    assert set(schema["properties"]) == set(LangfuseEvalReceipt.model_fields)
    document["grade"] = "verified"
    assert list(validator.iter_errors(document)) != []


def test_a_file_exported_by_a_real_langfuse_gets_a_receipt(capsule: Path) -> None:
    export = REPO / "tests/fixtures/langfuse-scores/langfuse-4.104.0-api-v3.json"
    names = ("numeric", "numeric-observation", "categorical", "boolean-true", "boolean-false",
             "changed")
    binding = EvaluatorBinding(
        "made-up-check", CARD, source=ScoreSource.CODE, categories=frozenset({"polite"})
    )
    bindings: dict[str, Any] = {
        "subjects": {
            ("trace", "2b66f734ab9f2cab1c5e653aa3b3cc92"): annotation_subject_digest(capsule),
            ("observation", "45c01ec921bca8be"): CALL,
        },
        "evaluators": {(name, "API"): binding for name in names},
    }
    import_langfuse_scores(capsule, read_langfuse_scores(export, **bindings))

    receipt = build_langfuse_receipt(capsule, export, **bindings)

    assert [e.status for e in receipt.scores] == ["recorded"] * len(names)
    assert (receipt.project_id, receipt.unmapped) == ("nova-live-project", ())
    assert check_langfuse_receipt(receipt, capsule, export).ok
    assert "a made-up comment" not in receipt.model_dump_json()
