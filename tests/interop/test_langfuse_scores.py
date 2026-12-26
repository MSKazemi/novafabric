"""Offline mapping of an exported Langfuse score file onto ``Score``.

``EXPORT`` is the unchanged answer of a self-hosted Langfuse 4.104.0 to
``GET /api/public/v3/scores?limit=100&fields=details,subject``, with made-up scores,
left by ``integrations/langfuse/live/check.py``. The other file shapes follow
Langfuse's published OpenAPI document.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture._tool_codec import encode_result
from novafabric.eval import score_submission
from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.scores import ScoreSource, ScoreValueType, append_score, read_scores
from novafabric.interop import langfuse_scores
from novafabric.interop.langfuse_scores import (
    MAX_RECORDS,
    EvaluatorBinding,
    LangfuseScoreImportError,
    import_langfuse_scores,
    map_langfuse_scores,
    read_langfuse_scores,
)

EXPORT = Path(__file__).parents[1] / "fixtures/langfuse-scores/langfuse-4.104.0-api-v3.json"
SPAN = "sha256:" + "a" * 64
CAPSULE = "sha256:" + "b" * 64
CARD = "sha256:" + "c" * 64
SUBJECTS = {("observation", "obs-1"): SPAN, ("trace", "tr-1"): CAPSULE}
EVALUATORS = {
    ("helpful", "ANNOTATION"): EvaluatorBinding("reviewers", CARD),
    ("passed", "EVAL"): EvaluatorBinding("judge-1", CARD, source=ScoreSource.JUDGE),
    ("tone", "API"): EvaluatorBinding(
        "tone-check", CARD, source=ScoreSource.CODE, categories=frozenset({"polite"})
    ),
}


def _score(**over: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": "s1",
        "name": "helpful",
        "source": "ANNOTATION",
        "dataType": "NUMERIC",
        "value": 0.25,
        "timestamp": "2026-01-02T03:04:05.000Z",
        "traceId": "tr-1",
        "observationId": "obs-1",
    }
    record.update(over)
    return {k: v for k, v in record.items() if v is not ...}


def _map(*records: dict[str, Any]) -> Any:
    return map_langfuse_scores(
        json.dumps(list(records)).encode(), subjects=SUBJECTS, evaluators=EVALUATORS
    )


def test_maps_both_shapes_and_keeps_no_free_text(tmp_path: Path) -> None:
    page = {
        "data": [
            _score(comment="SECRET-TEXT", authorUserId="u-9", metadata={"k": "SECRET-TEXT"}),
            {
                "id": "s2",
                "name": "passed",
                "source": "EVAL",
                "dataType": "BOOLEAN",
                "value": False,
                "timestamp": "2026-01-02T03:04:05Z",
                "subject": {"kind": "trace", "id": "tr-1"},
            },
            _score(id="s3", name="tone", source="API", dataType="CATEGORICAL",
                   value=0, stringValue="polite"),
        ],
        "meta": {"cursor": "next"},
    }
    path = tmp_path / "scores.json"
    path.write_text(json.dumps(page), encoding="utf-8")

    result = read_langfuse_scores(path, subjects=SUBJECTS, evaluators=EVALUATORS)

    assert result.unmapped == ()
    assert result.more_pages is True
    first, second, third = (m.score for m in result.mapped)
    assert (first.value, first.source, first.subject, first.subject_kind) == (
        0.25, ScoreSource.HUMAN, SPAN, "span")
    assert (second.value, second.value_type, second.subject_kind) == (
        False, ScoreValueType.BOOLEAN, "capsule")
    assert (third.value, third.source) == ("polite", ScoreSource.CODE)
    assert first.created_at == "2026-01-02T03:04:05+00:00"
    assert result.mapped[0].langfuse_id == "s1"
    assert "value" in result.mapped[2].not_carried
    assert result.mapped[0].not_carried == ("authorUserId", "comment", "metadata", "traceId")
    assert "SECRET-TEXT" not in repr(result)
    assert "u-9" not in repr(result)


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"observationId": "obs-unbound"}, "subject_not_bound"),
        ({"traceId": ..., "observationId": ..., "sessionId": "x"}, "unsupported_target"),
        ({"datasetRunId": "x"}, "unsupported_target"),
        # A record that names its target twice is not resolved to either.
        ({"subject": {"kind": "trace", "id": "tr-1"}}, "ambiguous_target"),
        ({"traceId": ..., "observationId": ..., "subject": "tr-1"}, "ambiguous_target"),
        ({"traceId": ..., "observationId": ...}, "no_target"),
        ({"name": "other"}, "evaluator_not_bound"),
        ({"source": "API"}, "evaluator_not_bound"),
        ({"source": "ROBOT"}, "unknown_source"),
        ({"dataType": "TEXT", "value": ..., "stringValue": "SECRET-TEXT"}, "free_text_data_type"),
        ({"dataType": ...}, "unknown_data_type"),
        ({"value": True}, "invalid_value"),
        ({"value": 10**400}, "invalid_value"),
        ({"dataType": "BOOLEAN", "value": 1, "stringValue": "False"}, "invalid_value"),
        ({"dataType": "BOOLEAN", "value": 2}, "invalid_value"),
        ({"dataType": "CATEGORICAL", "stringValue": "SECRET-TEXT"}, "category_not_declared"),
        ({"timestamp": ...}, "invalid_timestamp"),
        ({"timestamp": "2026-01-02T03:04:05"}, "invalid_timestamp"),
        ({"id": ...}, "invalid_id"),
    ],
)
def test_unmappable_record_is_reported_not_guessed(over: dict[str, Any], reason: str) -> None:
    result = _map(_score(**over))
    assert result.mapped == ()
    assert [u.reason for u in result.unmapped] == [reason]
    assert "SECRET-TEXT" not in repr(result)


def test_duplicate_ids_collapse_only_when_identical() -> None:
    assert len(_map(_score(), _score()).mapped) == 1
    result = _map(_score(), _score(value=0.5))
    assert result.mapped == ()
    assert [u.reason for u in result.unmapped] == ["conflicting_duplicate_id"] * 2


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        b"\xff",
        b"[1]",
        b'{"id": "a", "id": "b"}',
        b'[{"value": NaN}]',
        b"[" * 100_000,
        json.dumps([{}] * (MAX_RECORDS + 1)).encode(),
    ],
)
def test_bad_file_is_refused(data: bytes) -> None:
    with pytest.raises(LangfuseScoreImportError):
        map_langfuse_scores(data, subjects=SUBJECTS, evaluators=EVALUATORS)


def test_reader_refuses_oversize_and_non_file(tmp_path: Path) -> None:
    path = tmp_path / "big.json"
    path.write_bytes(b"[]" + b" " * 100)
    with pytest.raises(LangfuseScoreImportError):
        read_langfuse_scores(path, subjects={}, evaluators={}, max_bytes=10)
    with pytest.raises(LangfuseScoreImportError):
        read_langfuse_scores(tmp_path, subjects={}, evaluators={})


def test_bad_binding_is_the_callers_error() -> None:
    with pytest.raises(LangfuseScoreImportError):
        map_langfuse_scores(b"[]", subjects={("trace", "t"): "abc"}, evaluators={})


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    directory = tmp_path / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "01HZY0000000000000000000AA", "status": "success"}),
        encoding="utf-8",
    )
    return directory


def test_importing_the_same_file_again_adds_nothing(capsule: Path) -> None:
    subjects = {("trace", "tr-1"): annotation_subject_digest(capsule)}

    def run(**over: Any) -> list[tuple[str, str]]:
        record = _score(observationId=..., comment="SECRET-TEXT", **over)
        result = map_langfuse_scores(
            json.dumps([record]).encode(), subjects=subjects, evaluators=EVALUATORS
        )
        return [(item.status, item.grade) for item in import_langfuse_scores(capsule, result)]

    assert run() == [("imported", "imported_unverified")]
    before = (capsule / "scores.jsonl").read_bytes()
    assert run() == [("already_imported", "imported_unverified")]
    # The file does not say which of two values is the newer one.
    assert run(value=0.5) == [("conflict", "imported_unverified")]
    assert (capsule / "scores.jsonl").read_bytes() == before
    (score,) = read_scores(capsule / "scores.jsonl")
    assert (score.value, score.external_ref) == (0.25, "langfuse:s1")
    assert b"SECRET-TEXT" not in before


def test_the_same_score_id_in_two_projects_is_two_scores() -> None:
    def imported(project: Any) -> str:
        (mapped,) = _map(_score(projectId=project)).mapped
        return mapped.score.score_id

    assert imported("proj-a") == imported("proj-a")
    assert len({imported("proj-a"), imported("proj-b"), imported(...)}) == 3


def test_a_score_of_another_capsule_is_skipped(capsule: Path) -> None:
    (item,) = import_langfuse_scores(capsule, _map(_score()))
    assert (item.status, item.score_id) == ("subject_not_in_capsule", None)
    assert not (capsule / "scores.jsonl").exists()


@pytest.mark.parametrize(
    ("result_stored", "status"), [(False, "imported"), (True, "subject_not_in_capsule")]
)
def test_only_a_call_whose_result_is_not_stored_records_a_digest_to_bind(
    capsule: Path, result_stored: bool, status: str
) -> None:
    """The guide says so. A digest beside a stored result would cost a redaction of all of it."""
    digest = encode_result({"n": 1}, keep_value=False).digest
    encoded = encode_result({"n": 1}, keep_value=result_stored)
    call = {"result": encoded.result, "extensions": {"io.novafabric.result_digest": encoded.digest}}
    (capsule / "tool-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    assert digest is not None
    result = map_langfuse_scores(
        json.dumps([_score()]).encode(),
        subjects={("observation", "obs-1"): digest},
        evaluators=EVALUATORS,
    )
    assert [item.status for item in import_langfuse_scores(capsule, result)] == [status]


def test_a_file_exported_by_a_real_langfuse_is_imported(capsule: Path) -> None:
    (capsule / "tool-calls.jsonl").write_text(
        json.dumps({"extensions": {"io.novafabric.result_digest": SPAN}}) + "\n", encoding="utf-8"
    )
    whole = annotation_subject_digest(capsule)
    binding = EvaluatorBinding(
        "made-up-check", CARD, source=ScoreSource.CODE, categories=frozenset({"polite"})
    )
    expected = {
        "numeric": (0.25, ScoreValueType.NUMERIC, whole),
        "numeric-observation": (3, ScoreValueType.NUMERIC, SPAN),
        "categorical": ("polite", ScoreValueType.CATEGORICAL, whole),
        "boolean-true": (True, ScoreValueType.BOOLEAN, SPAN),
        "boolean-false": (False, ScoreValueType.BOOLEAN, whole),
        "changed": (0.9, ScoreValueType.NUMERIC, whole),
    }

    result = read_langfuse_scores(
        EXPORT,
        subjects={
            ("trace", "2b66f734ab9f2cab1c5e653aa3b3cc92"): whole,
            ("observation", "45c01ec921bca8be"): SPAN,
        },
        evaluators={(name, "API"): binding for name in expected},
    )

    assert (result.unmapped, result.more_pages) == ((), False)
    assert {i.langfuse_id for i in result.mapped if "comment" in i.not_carried} == {
        "score-numeric", "score-boolean-true"}
    for status in ("imported", "already_imported"):
        items = import_langfuse_scores(capsule, result)
        assert {(item.status, item.grade) for item in items} == {(status, "imported_unverified")}
    scores = read_scores(capsule / "scores.jsonl")
    assert len(scores) == len(expected)
    assert {s.name: (s.value, s.value_type, s.subject) for s in scores} == expected
    assert {s.external_ref for s in scores} == {f"langfuse:score-{name}" for name in expected}
    assert {s.created_at for s in scores} == {"2026-12-01T10:00:00+00:00"}
    comment = "a made-up comment that must not be imported"
    assert comment in EXPORT.read_text(encoding="utf-8")
    assert comment not in (capsule / "scores.jsonl").read_text(encoding="utf-8")


def _several(capsule: Path, count: int) -> Any:
    records = [_score(id=f"s{index}", observationId=...) for index in range(count)]
    subjects = {("trace", "tr-1"): annotation_subject_digest(capsule)}
    return map_langfuse_scores(
        json.dumps(records).encode(), subjects=subjects, evaluators=EVALUATORS
    )


def test_an_import_reads_the_scores_once(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[Path] = []
    real = score_submission.capsule_scores

    def counted(directory: Path) -> Any:
        reads.append(directory)
        return real(directory)

    hashed: list[Path] = []
    known = score_submission.capsule_known_digests

    def counted_hash(directory: Path) -> Any:
        hashed.append(directory)
        return known(directory)

    monkeypatch.setattr(score_submission, "capsule_scores", counted)
    monkeypatch.setattr(score_submission, "capsule_known_digests", counted_hash)
    result = _several(capsule, 6)
    for status in ("imported", "already_imported"):
        reads.clear()
        assert [i.status for i in import_langfuse_scores(capsule, result)] == [status] * 6
        assert len(reads) == 1 and len(hashed) == 1
    assert len(read_scores(capsule / "scores.jsonl")) == 6


def test_an_import_sees_what_another_writer_adds_meanwhile(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _several(capsule, 4)
    same, changed = result.mapped[2].score, result.mapped[3].score
    real, calls = langfuse_scores.submit_request, []

    def submit(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        if len(calls) == 2:
            append_score(capsule / "scores.jsonl", same)
        if len(calls) == 3:
            append_score(capsule / "scores.jsonl", changed.model_copy(update={"value": 0.5}))
        return real(*args, **kwargs)

    monkeypatch.setattr(langfuse_scores, "submit_request", submit)
    assert [item.status for item in import_langfuse_scores(capsule, result)] == [
        "imported", "imported", "already_imported", "conflict",
    ]
    ids = [score.score_id for score in read_scores(capsule / "scores.jsonl")]
    assert len(ids) == len(set(ids)) == 4
