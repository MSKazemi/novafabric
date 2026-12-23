"""MLflow score provenance receipt: unknowns stay unknown, remote drift is stale."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.interop.mlflow_link import MlflowLinkError
from novafabric.interop.mlflow_scores import check_score_receipt, score_receipt

TRACE = "tr-" + "a" * 32
REVIEWER = "reviewer@example.invalid"
COMMENT = "the answer names the wrong city"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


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
    value: Any = 0.9,
    *,
    source_type: str = "LLM_JUDGE",
    source_id: str = "judge-model",
    span_id: str | None = None,
) -> Any:
    return SimpleNamespace(
        assessment_id=assessment_id,
        name="correct",
        source=SimpleNamespace(source_type=source_type, source_id=source_id),
        feedback=SimpleNamespace(value=value, error=None),
        rationale=COMMENT,
        span_id=span_id,
        valid=True,
    )


class FakeClient:
    def __init__(self, *assessments: Any) -> None:
        self.assessments = list(assessments)

    def get_trace(self, trace_id: str) -> Any:
        return SimpleNamespace(info=SimpleNamespace(assessments=self.assessments))


def test_missing_provenance_is_unknown_and_never_evidence_grade(capsule: Path) -> None:
    before = sorted(p.name for p in capsule.iterdir())
    receipt = score_receipt(
        capsule,
        TRACE,
        client=FakeClient(assessment(), assessment("a-2", source_id="default")),
    )

    first, second = receipt.scores
    assert (receipt.dataset, receipt.dataset_revision, receipt.dataset_split) == (
        "unknown",
        "unknown",
        "unknown",
    )
    assert first.scorer == "judge-model"
    assert first.scorer_version == "unknown"
    assert first.span_id is None
    assert first.grade == "imported_unverified"
    assert second.scorer == "unknown"
    assert sorted(p.name for p in capsule.iterdir()) == before


def test_declared_provenance_is_kept_and_content_is_not(capsule: Path) -> None:
    human = assessment(value="Paris", source_type="HUMAN", source_id=REVIEWER, span_id="s-1")
    receipt = score_receipt(
        capsule,
        TRACE,
        client=FakeClient(human),
        scorer_versions={"correct": "v3"},
        dataset="qa",
        dataset_revision="r7",
    )

    [entry] = receipt.scores
    assert (receipt.dataset_revision, entry.scorer_version, entry.span_id) == ("r7", "v3", "s-1")
    assert entry.value is None
    assert str(entry.value_digest).startswith("hmac-sha256:")
    for secret in (REVIEWER, COMMENT, "Paris"):
        assert secret not in receipt.model_dump_json()


def test_changed_remote_score_is_stale_and_receipt_is_unchanged(capsule: Path) -> None:
    client = FakeClient(assessment())
    receipt = score_receipt(capsule, TRACE, client=client)
    original = receipt.model_dump_json()
    assert check_score_receipt(receipt, client=client).state == "current"

    client.assessments = [assessment(value=0.1), assessment("a-2")]
    check = check_score_receipt(receipt, client=client)

    assert check.state == "stale"
    assert (check.changed, check.added, check.missing) == (("a-1",), ("a-2",), ())
    assert receipt.model_dump_json() == original
    client.assessments = []
    assert check_score_receipt(receipt, client=client).missing == ("a-1",)


def test_another_digest_key_is_unverifiable_not_current(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeClient(assessment())
    receipt = score_receipt(capsule, TRACE, client=client)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "other"))

    assert check_score_receipt(receipt, client=client).state == "unverifiable"


def test_unreadable_trace_is_refused_without_the_error_text(capsule: Path) -> None:
    class Broken:
        def get_trace(self, trace_id: str) -> Any:
            raise RuntimeError("http://user:" + "pw@host")

    with pytest.raises(MlflowLinkError) as caught:
        score_receipt(capsule, TRACE, client=Broken())
    assert "host" not in str(caught.value)
