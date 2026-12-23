"""Offline mapping of an exported Langfuse score file onto ``Score``.

The file shapes follow Langfuse's published OpenAPI document; they are not an
export taken from a running Langfuse.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.eval.scores import ScoreSource, ScoreValueType
from novafabric.interop.langfuse_scores import (
    MAX_RECORDS,
    EvaluatorBinding,
    LangfuseScoreImportError,
    map_langfuse_scores,
    read_langfuse_scores,
)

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
