"""MLflow human feedback into ``scores.jsonl``: digests by default, offline fake."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.eval.scores import effective_scores, read_scores
from novafabric.interop.mlflow_feedback import import_feedback
from novafabric.interop.mlflow_link import MlflowLinkError

TRACE = "tr-" + "a" * 32
REVIEWER = "reviewer@example.invalid"
COMMENT = "the answer names the wrong city"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    directory = tmp_path / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "01HZY0000000000000000000AA", "status": "success"}),
        encoding="utf-8",
    )
    return directory


def assessment(
    assessment_id: str = "a-1",
    value: Any = True,
    *,
    source_type: str = "HUMAN",
    overrides: str | None = None,
    valid: bool = True,
    at: int = 1_700_000_000_000,
) -> Any:
    return SimpleNamespace(
        assessment_id=assessment_id,
        name="correct",
        source=SimpleNamespace(source_type=source_type, source_id=REVIEWER),
        feedback=SimpleNamespace(value=value, error=None),
        rationale=COMMENT,
        overrides=overrides,
        valid=valid,
        create_time_ms=at,
    )


class FakeClient:
    def __init__(self, *assessments: Any) -> None:
        self.assessments = list(assessments)

    def get_trace(self, trace_id: str) -> Any:
        return SimpleNamespace(info=SimpleNamespace(assessments=self.assessments))


def test_default_level_keeps_digests_not_content_or_identity(capsule: Path) -> None:
    receipt = import_feedback(capsule, TRACE, client=FakeClient(assessment(value="Paris")))

    [item] = receipt.items
    [score] = read_scores(capsule / "scores.jsonl")
    assert item.status == "imported"
    assert item.score_id == score.score_id
    assert score.source.value == "human"
    assert str(score.value).startswith("hmac-sha256:")
    assert score.evaluator_id.startswith("mlflow:human:hmac-sha256:")
    assert item.rationale is None
    assert item.rationale_digest is not None
    written = (capsule / "scores.jsonl").read_text() + receipt.model_dump_json()
    for secret in (REVIEWER, COMMENT, "Paris"):
        assert secret not in written


def test_forensic_level_keeps_redacted_content(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    key = "AKIA" + "IOSFODNN7EXAMPLE"
    feedback = assessment(value="Paris")
    feedback.rationale = f"leaked {key} here"

    receipt = import_feedback(capsule, TRACE, client=FakeClient(feedback))

    [score] = read_scores(capsule / "scores.jsonl")
    assert score.value == "Paris"
    assert score.evaluator_id == f"mlflow:human:{REVIEWER}"
    rationale = receipt.items[0].rationale
    assert rationale is not None and rationale.startswith("leaked ")
    assert key not in rationale


def test_importing_twice_appends_once(capsule: Path) -> None:
    client = FakeClient(assessment())
    first = import_feedback(capsule, TRACE, client=client)
    second = import_feedback(capsule, TRACE, client=client)

    assert second.items[0].status == "already_imported"
    assert second.items[0].score_id == first.items[0].score_id
    assert len(read_scores(capsule / "scores.jsonl")) == 1


def test_changed_value_under_same_id_is_a_conflict(capsule: Path) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(assessment(value=True)))
    receipt = import_feedback(capsule, TRACE, client=FakeClient(assessment(value=False)))

    assert receipt.items[0].status == "conflict"
    assert [s.value for s in read_scores(capsule / "scores.jsonl")] == [True]


def test_override_supersedes_the_original(capsule: Path) -> None:
    client = FakeClient(
        assessment("a-2", False, overrides="a-1", at=1_700_000_001_000),
        assessment("a-1", True, valid=False),
    )
    import_feedback(capsule, TRACE, client=client)

    scores = read_scores(capsule / "scores.jsonl")
    assert len(scores) == 2
    assert [s.value for s in effective_scores(scores)] == [False]


def test_non_human_and_unsupported_values_are_skipped(capsule: Path) -> None:
    client = FakeClient(
        assessment("a-1", source_type="LLM_JUDGE"),
        assessment("a-2", ["a", "list"]),
        assessment("a-3", valid=False),
    )
    receipt = import_feedback(capsule, TRACE, client=client)

    assert [i.status for i in receipt.items] == [
        "skipped_not_human",
        "skipped_unsupported_value",
        "skipped_overridden",
    ]
    assert not (capsule / "scores.jsonl").exists()


def test_unreadable_trace_raises_without_the_error_text(capsule: Path) -> None:
    class Broken:
        def get_trace(self, trace_id: str) -> Any:
            raise RuntimeError("https://user:pw@host refused")

    with pytest.raises(MlflowLinkError) as caught:
        import_feedback(capsule, TRACE, client=Broken())
    assert "pw@host" not in str(caught.value)


def test_no_destination_raises(capsule: Path) -> None:
    with pytest.raises(MlflowLinkError):
        import_feedback(capsule, TRACE)


def test_missing_capsule_raises(tmp_path: Path) -> None:
    with pytest.raises(MlflowLinkError):
        import_feedback(tmp_path / "nope", TRACE, client=FakeClient())
