"""MLflow feedback into ``scores.jsonl``: digests by default, offline fake."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.eval import score_submission
from novafabric.eval.scores import Score, append_score, effective_scores, read_scores
from novafabric.interop import mlflow_feedback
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


def test_reviewer_role_is_digested_by_default(capsule: Path) -> None:
    feedback = assessment()
    feedback.metadata = {"reviewer_role": "clinician"}

    import_feedback(capsule, TRACE, client=FakeClient(feedback))

    [score] = read_scores(capsule / "scores.jsonl")
    assert score.reviewer_role is not None
    assert score.reviewer_role.startswith("hmac-sha256:")
    assert "clinician" not in (capsule / "scores.jsonl").read_text()


def test_reviewer_role_text_is_kept_at_a_payload_level(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    feedback = assessment()
    feedback.metadata = {"job": "clinician"}

    import_feedback(capsule, TRACE, client=FakeClient(feedback), role_key="job")

    assert read_scores(capsule / "scores.jsonl")[0].reviewer_role == "clinician"


def test_no_role_in_mlflow_records_none(capsule: Path) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(assessment()))

    assert "reviewer_role" not in (capsule / "scores.jsonl").read_text()


def test_deleted_feedback_is_withdrawn_once_and_history_kept(capsule: Path) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(assessment()))
    before = (capsule / "scores.jsonl").read_text()

    first = import_feedback(capsule, TRACE, client=FakeClient())
    second = import_feedback(capsule, TRACE, client=FakeClient())

    assert [i.status for i in first.items] == ["withdrawn"]
    assert second.items == ()
    assert (capsule / "scores.jsonl").read_text().startswith(before)
    scores = read_scores(capsule / "scores.jsonl")
    assert [s.withdrawn for s in scores] == [None, True]
    assert effective_scores(scores) == []


def test_invalidated_feedback_is_withdrawn(capsule: Path) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(assessment()))
    receipt = import_feedback(capsule, TRACE, client=FakeClient(assessment(valid=False)))

    assert [i.status for i in receipt.items] == ["skipped_overridden", "withdrawn"]
    assert effective_scores(read_scores(capsule / "scores.jsonl")) == []


def test_another_trace_is_not_withdrawn(capsule: Path) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(assessment()))
    receipt = import_feedback(capsule, "tr-" + "b" * 32, client=FakeClient())

    assert receipt.items == ()
    assert len(effective_scores(read_scores(capsule / "scores.jsonl"))) == 1


def test_deleting_an_override_reinstates_the_original(capsule: Path) -> None:
    override = assessment("a-2", False, overrides="a-1", at=1_700_000_001_000)
    import_feedback(
        capsule, TRACE, client=FakeClient(assessment("a-1", True, valid=False), override)
    )
    client = FakeClient(assessment("a-1", True))

    first = import_feedback(capsule, TRACE, client=client)
    second = import_feedback(capsule, TRACE, client=client)

    assert [i.status for i in first.items] == ["reinstated", "withdrawn"]
    assert [i.status for i in second.items] == ["already_imported"]
    scores = read_scores(capsule / "scores.jsonl")
    assert len(scores) == 4
    assert [s.value for s in effective_scores(scores)] == [True]

    import_feedback(capsule, TRACE, client=FakeClient())
    assert effective_scores(read_scores(capsule / "scores.jsonl")) == []


def test_withdrawal_must_name_what_it_withdraws(capsule: Path) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(assessment()))
    [score] = read_scores(capsule / "scores.jsonl")

    with pytest.raises(ValueError, match="must name"):
        Score.model_validate({**score.model_dump(), "withdrawn": True})


def edited(item: Any, **changes: Any) -> Any:
    """The same assessment after an update in MLflow, which keeps the id and the source."""
    value = changes.pop("value", item.feedback.value)
    error = changes.pop("error", None)
    return SimpleNamespace(
        **{
            **vars(item),
            "feedback": SimpleNamespace(value=value, error=error),
            "last_update_time_ms": 1_700_000_005_000,
            **changes,
        }
    )


def statuses(receipt: Any) -> list[str]:
    return [item.status for item in receipt.items]


def counted(capsule: Path) -> list[Any]:
    return [s.value for s in effective_scores(read_scores(capsule / "scores.jsonl"))]


def test_a_changed_value_is_a_new_record_and_history_is_kept(capsule: Path) -> None:
    first = assessment(value=True)
    import_feedback(capsule, TRACE, client=FakeClient(first))
    before = (capsule / "scores.jsonl").read_text()
    changed = FakeClient(edited(first, value=False))

    receipt = import_feedback(capsule, TRACE, client=changed)
    again = import_feedback(capsule, TRACE, client=changed)

    assert statuses(receipt) == ["revised"]
    assert statuses(again) == ["already_imported"]
    assert (capsule / "scores.jsonl").read_text().startswith(before)
    old, new = read_scores(capsule / "scores.jsonl")
    assert new.supersedes == old.score_id
    assert receipt.items[0].score_id == again.items[0].score_id == new.score_id
    assert new.created_at == "2023-11-14T22:13:25+00:00"  # when it was changed in MLflow
    assert counted(capsule) == [False]


def test_a_value_changed_back_and_forth_is_followed(capsule: Path) -> None:
    first = assessment(value=True)
    for value in (True, False, True, 0.5, "Paris"):
        import_feedback(capsule, TRACE, client=FakeClient(edited(first, value=value)))

    log = read_scores(capsule / "scores.jsonl")
    assert len(log) == len({s.score_id for s in log}) == 5
    assert [s.supersedes for s in log[1:]] == [s.score_id for s in log[:-1]]
    assert len(counted(capsule)) == 1

    receipt = import_feedback(capsule, TRACE, client=FakeClient())
    assert statuses(receipt) == ["withdrawn"]
    assert counted(capsule) == []


def test_a_changed_text_or_role_is_revised_and_stays_a_digest(capsule: Path) -> None:
    first = assessment(value="Paris")
    import_feedback(capsule, TRACE, client=FakeClient(first))
    text = edited(first, value="Rome")
    role = edited(first, value="Rome", metadata={"reviewer_role": "clinician"})

    assert statuses(import_feedback(capsule, TRACE, client=FakeClient(text))) == ["revised"]
    assert statuses(import_feedback(capsule, TRACE, client=FakeClient(role))) == ["revised"]
    written = (capsule / "scores.jsonl").read_text()
    for secret in ("Paris", "Rome", "clinician", REVIEWER):
        assert secret not in written


def test_a_text_that_cannot_be_compared_is_a_conflict(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feedback = assessment(value="Paris")
    import_feedback(capsule, TRACE, client=FakeClient(feedback))
    before = (capsule / "scores.jsonl").read_text()

    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    receipt = import_feedback(capsule, TRACE, client=FakeClient(feedback))
    assert statuses(receipt) == ["conflict"]
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(capsule.parent / "another-home"))  # another key
    receipt = import_feedback(capsule, TRACE, client=FakeClient(feedback))

    assert statuses(receipt) == ["conflict"]
    assert receipt.items[0].score_id is None
    assert (capsule / "scores.jsonl").read_text() == before


def test_a_renamed_feedback_is_a_conflict(capsule: Path) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(assessment()))
    renamed = edited(assessment(), name="other", value=False)

    receipt = import_feedback(capsule, TRACE, client=FakeClient(renamed))

    assert statuses(receipt) == ["conflict"]
    assert counted(capsule) == [True]


def test_a_local_correction_is_not_replaced_by_a_changed_value(capsule: Path) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(assessment(value=0.25)))
    [score] = read_scores(capsule / "scores.jsonl")
    fields = score.model_dump(exclude={"score_id", "external_ref", "value"})
    ours = Score(**{**fields, "value": 0.75, "supersedes": score.score_id})
    append_score(capsule / "scores.jsonl", ours)

    same = import_feedback(capsule, TRACE, client=FakeClient(assessment(value=0.25)))
    changed = import_feedback(
        capsule, TRACE, client=FakeClient(edited(assessment(), value=0.5))
    )

    assert statuses(same) == ["already_imported"]
    assert statuses(changed) == ["conflict"]
    assert counted(capsule) == [0.75]


@pytest.mark.parametrize(
    "change",
    [{"value": ["a"]}, {"value": None}, {"value": float("nan")}, {"error": "timeout"}],
)
def test_a_value_changed_into_no_score_is_withdrawn(
    capsule: Path, change: dict[str, Any]
) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(assessment()))
    broken = FakeClient(edited(assessment(), **change))

    first = import_feedback(capsule, TRACE, client=broken)
    second = import_feedback(capsule, TRACE, client=broken)
    assert statuses(first) == ["skipped_unsupported_value", "withdrawn"]
    assert statuses(second) == ["skipped_unsupported_value"]
    assert counted(capsule) == []

    repaired = FakeClient(edited(assessment(), value=False))
    assert statuses(import_feedback(capsule, TRACE, client=repaired)) == ["reinstated"]
    assert counted(capsule) == [False]


def judge(assessment_id: str = "j-1", value: Any = False, **more: Any) -> Any:
    made = assessment(assessment_id, value, source_type="LLM_JUDGE", **more)
    made.source.source_id = "openai:/a-model"
    return made


def test_judges_and_code_are_recorded_as_such_when_asked_for(capsule: Path) -> None:
    code = assessment("c-1", 0.5, source_type="CODE")
    code.source.source_id = "default"
    client = FakeClient(assessment(), judge(), code)

    assert statuses(import_feedback(capsule, TRACE, client=client)) == [
        "imported", "skipped_not_human", "skipped_not_human"
    ]
    receipt = import_feedback(
        capsule, TRACE, client=client, sources=("human", "judge", "code")
    )

    assert statuses(receipt) == ["already_imported", "imported", "imported"]
    human, model, program = read_scores(capsule / "scores.jsonl")
    assert [s.source.value for s in (human, model, program)] == ["human", "judge", "code"]
    assert model.evaluator_id == "mlflow:judge:openai:/a-model"
    assert program.evaluator_id == "mlflow:code:unknown"
    assert counted(capsule) == [True, False, 0.5]  # opinions that differ are all kept
    assert COMMENT not in receipt.model_dump_json()


def test_a_human_only_import_leaves_a_standing_judge_score(capsule: Path) -> None:
    import_feedback(capsule, TRACE, client=FakeClient(judge()), sources=("judge",))

    assert statuses(import_feedback(capsule, TRACE, client=FakeClient(judge()))) == [
        "skipped_not_human"
    ]
    assert counted(capsule) == [False]
    assert statuses(import_feedback(capsule, TRACE, client=FakeClient())) == ["withdrawn"]
    assert counted(capsule) == []


@pytest.mark.parametrize("human_first", [False, True])
def test_a_judge_score_never_counts_next_to_its_human_override(
    capsule: Path, human_first: bool
) -> None:
    client = FakeClient(
        judge(valid=False), assessment("a-2", True, overrides="j-1", at=1_700_000_001_000)
    )
    if human_first:
        import_feedback(capsule, TRACE, client=client)
    receipt = import_feedback(capsule, TRACE, client=client, sources=("human", "judge"))

    assert statuses(receipt) == (
        ["skipped_overridden", "already_imported"] if human_first else ["imported", "imported"]
    )
    assert counted(capsule) == [True]


def test_an_override_under_another_name_withdraws_the_original(capsule: Path) -> None:
    override = assessment("a-2", False, overrides="a-1", at=1_700_000_001_000)
    override.name = "other"

    receipt = import_feedback(
        capsule, TRACE, client=FakeClient(assessment("a-1", True, valid=False), override)
    )

    assert statuses(receipt) == ["imported", "imported", "withdrawn"]
    assert counted(capsule) == [False]


@pytest.mark.parametrize("sources", [("HUMAN",), ("human", "robot"), "human"])
def test_an_unknown_source_is_refused(capsule: Path, sources: Any) -> None:
    with pytest.raises(MlflowLinkError, match="sources"):
        import_feedback(capsule, TRACE, client=FakeClient(assessment()), sources=sources)
    assert not (capsule / "scores.jsonl").exists()


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """One entry for each time the scores are read or the whole capsule is hashed."""
    seen: list[str] = []

    def count(name: str) -> None:
        real = getattr(score_submission, name)

        def counted(directory: Any) -> Any:
            seen.append(name)
            return real(directory)

        monkeypatch.setattr(score_submission, name, counted)

    count("capsule_scores")
    count("capsule_known_digests")
    return seen


def test_an_import_reads_the_scores_once(capsule: Path, reads: list[str]) -> None:
    for value, status, expected in (
        (1.0, "imported", ["capsule_scores", "capsule_known_digests"]),
        (1.0, "already_imported", ["capsule_scores"]),
        (2.0, "revised", ["capsule_scores", "capsule_known_digests"]),
    ):
        reads.clear()
        client = FakeClient(*(assessment(f"a-{n}", value) for n in range(6)))
        items = import_feedback(capsule, TRACE, client=client).items
        assert [i.status for i in items] == [status] * 6
        assert reads == expected
    assert len(read_scores(capsule / "scores.jsonl")) == 12


def test_an_import_sees_what_another_writer_adds_meanwhile(
    capsule: Path, reads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = [assessment(f"a-{n}") for n in range(3)]
    ours = FakeClient(*first, assessment("a-3", True))
    theirs = FakeClient(*first, assessment("a-3", False))
    real, calls = mlflow_feedback.submit_request, []

    def submit(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        if len(calls) == 2:  # one item is written; another import now writes the rest
            import_feedback(capsule, TRACE, client=theirs)
        return real(*args, **kwargs)

    monkeypatch.setattr(mlflow_feedback, "submit_request", submit)
    assert [i.status for i in import_feedback(capsule, TRACE, client=ours).items] == [
        "imported", "already_imported", "already_imported", "conflict",
    ]
    scores = read_scores(capsule / "scores.jsonl")
    assert len({s.score_id for s in scores}) == len(scores) == 4
    # Ours at the start, theirs, and ours once more after their change.
    assert reads.count("capsule_scores") == 3
