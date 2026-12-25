"""Exports opened by the real ``inspect-ai`` reader.

Skipped where ``inspect-ai`` is not installed; ``optional-integrations.yml`` installs
the version these were written against and fails on a skip.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from _captured_openai_run import MODEL, USAGE, capture_run

from novafabric.eval.inspect_eval_log import export_eval_archive, import_eval_archive
from novafabric.eval.inspect_interop import export_inspect_log
from novafabric.eval.scores import SCORES_FILENAME, Score, ScoreSource, ScoreValueType, append_score

_DIGEST = "sha256:" + "0" * 64


def _read(capsule: Path, tmp_path: Path, fmt: str) -> Any:
    log_api = pytest.importorskip("inspect_ai.log")
    out = tmp_path / f"out.{fmt}"
    if fmt == "eval":
        assert export_eval_archive(capsule, out) is False
        # The listing Inspect's viewer reads, beside the samples themselves.
        (summary,) = log_api.read_eval_log_sample_summaries(str(out))
        (sample,) = log_api.read_eval_log(str(out)).samples
        assert (summary.id, summary.epoch) == (sample.id, sample.epoch)
        assert summary.model_usage == sample.model_usage
        assert summary.error == (sample.error.message if sample.error else None)
    else:
        out.write_text(json.dumps(export_inspect_log(capsule)), encoding="utf-8")
    return log_api.read_eval_log(str(out))


@pytest.mark.parametrize("fmt", ["eval", "json"])
def test_real_inspect_reads_a_captured_run(tmp_path: Path, fmt: str) -> None:
    pytest.importorskip("inspect_ai")
    capsule = capture_run(tmp_path / "run", [USAGE, USAGE])
    values: dict[str, tuple[bool | float | str, ScoreValueType]] = {
        "exact": (True, ScoreValueType.BOOLEAN),
        "quality": (0.75, ScoreValueType.NUMERIC),
        "verdict": ("good", ScoreValueType.CATEGORICAL),
    }
    for name, (value, kind) in values.items():
        append_score(
            capsule / SCORES_FILENAME,
            Score(
                subject=_DIGEST,
                subject_kind="capsule",
                name=name,
                value=value,
                value_type=kind,
                source=ScoreSource.CODE,
                evaluator_id="test",
                eval_card_digest=_DIGEST,
            ),
        )

    log = _read(capsule, tmp_path, fmt)

    assert (log.status, log.error, log.eval.model) == ("success", None, MODEL)
    assert log.eval.run_id == capsule.name
    assert (log.results.total_samples, log.results.completed_samples) == (1, 1)
    (sample,) = log.samples
    assert (sample.id, sample.epoch, sample.error) == (capsule.name, 1, None)
    assert {k: s.value for k, s in sample.scores.items()} == {
        k: value for k, (value, _) in values.items()
    }
    assert set(log.stats.model_usage) == set(sample.model_usage) == {MODEL}
    for usage in (log.stats.model_usage[MODEL], sample.model_usage[MODEL]):
        # Two calls of 11 input tokens, 4 of them cached; Inspect counts those apart.
        assert (usage.input_tokens, usage.input_tokens_cache_read) == (14, 8)
        assert (usage.output_tokens, usage.total_tokens) == (6, 28)


@pytest.mark.parametrize("fmt", ["eval", "json"])
def test_real_inspect_reads_a_failed_run_as_an_error(tmp_path: Path, fmt: str) -> None:
    pytest.importorskip("inspect_ai")
    log = _read(capture_run(tmp_path / "run", [USAGE], fail=True), tmp_path, fmt)
    (sample,) = log.samples
    assert log.status == "error"
    assert "exit code 1" in log.error.message
    assert sample.error.message == log.error.message
    assert (log.results.total_samples, log.results.completed_samples) == (1, 0)


@pytest.mark.parametrize("fmt", ["eval", "json"])
def test_real_inspect_sees_missing_usage_as_absent_not_zero(tmp_path: Path, fmt: str) -> None:
    pytest.importorskip("inspect_ai")
    log = _read(capture_run(tmp_path / "run", [None]), tmp_path, fmt)
    (sample,) = log.samples
    assert log.stats.model_usage == {}
    assert sample.model_usage == {}
    assert log.eval.metadata["dev.novafabric.token_usage"] == "unknown"
    assert sample.metadata["dev.novafabric.unknown_usage"] == {
        MODEL: {"calls": 1, "calls_without_usage": 1}
    }


def test_real_inspect_reads_the_export_of_an_imported_log(tmp_path: Path) -> None:
    log_api = pytest.importorskip("inspect_ai.log")
    header = {
        "version": 2,
        "status": "success",
        "eval": {"task": "t", "model": "x", "created": "2026-01-01T00:00:00+00:00"},
        "results": {
            "total_samples": 2,
            "completed_samples": 1,
            "scores": [
                {"name": "match", "scorer": "match",
                 "metrics": {"accuracy": {"name": "accuracy", "value": 1.0}}}
            ],
        },
    }
    scored = {"id": "q1", "epoch": 1, "input": "PROMPT-TEXT", "scores": {"match": {"value": "C"}}}
    errored = {"id": "q2", "epoch": 1, "error": {"message": "ERROR-TEXT"}}
    with zipfile.ZipFile(tmp_path / "in.eval", "w") as zf:
        zf.writestr("header.json", json.dumps(header))
        zf.writestr("samples/q1_epoch_1.json", json.dumps(scored))
        zf.writestr("samples/q2_epoch_1.json", json.dumps(errored))
    import_eval_archive(tmp_path / "in.eval", tmp_path / "c")
    out = tmp_path / "out.eval"

    export_eval_archive(tmp_path / "c", out)
    log = log_api.read_eval_log(str(out))

    assert (log.status, log.eval.task, log.eval.model) == ("success", "t", "x")
    assert (log.results.total_samples, log.results.completed_samples) == (2, 1)
    # The viewer shows the first metric as the run's score.
    assert [(m.name, m.value) for m in log.results.scores[0].metrics.values()] == [
        ("accuracy", 1.0)
    ]
    assert [(s.id, s.input, s.error is None) for s in log.samples] == [
        ("q1", "", True),
        ("q2", "", False),
    ]
    assert len(log_api.read_eval_log_sample_summaries(str(out))) == 2
    assert log.eval.metadata["dev.novafabric.export_notes"]
