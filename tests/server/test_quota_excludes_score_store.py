"""Storage quotas count the capsule store only, and the documentation says so.

Scores kept for a sealed capsule are written to the score store under the data
directory, not into the capsule store the quota walks. They are not counted:
usage is derived from the capsule store and compared with the metered per-workspace
ledger, and a byte count no workspace's ingest was metered for would show as drift
that no one could attribute (ADR-0208). This pins the behaviour, so a change to it
is a decision, and keeps the documented reason in step.
"""

from __future__ import annotations

from pathlib import Path

from novafabric.eval.score_store import FileScoreStore, ScoreKey
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType
from novafabric.server.quotas import measure_capsule_store

DOC = Path(__file__).parents[2] / "docs" / "ops" / "quotas-and-rate-limits.md"


def _score() -> Score:
    digest = "sha256:" + "0" * 64
    return Score(
        subject=digest,
        name="quality",
        value=1.0,
        value_type=ScoreValueType.NUMERIC,
        source=ScoreSource.CODE,
        evaluator_id="ci://x",
        eval_card_digest=digest,
    )


def test_score_store_bytes_do_not_change_the_quota_usage(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    (capsules / "run-1").mkdir(parents=True)
    (capsules / "run-1" / "capsule.yaml").write_text("run_id: run-1\n")
    before = measure_capsule_store(capsules)

    store = FileScoreStore(tmp_path)  # the data directory: the capsule store sits in it
    for _ in range(50):
        store.append(ScoreKey(run_id="run-1", seal_id="seal-1"), _score())
    assert (tmp_path / "scores" / "run-1" / "seal-1.jsonl").stat().st_size > 0

    assert measure_capsule_store(capsules) == before


def test_the_quota_documentation_says_the_score_store_is_not_counted() -> None:
    text = " ".join(DOC.read_text().split())
    assert "score store" in text
    assert "is not counted" in text
