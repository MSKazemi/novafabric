from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any, Literal

from .models import AggregatedJudgment, JudgeResult


def raw_agreement(verdicts: Sequence[str]) -> float | None:
    """Share of the judge pairs that gave the same verdict (None with < 2 judges)."""
    n = len(verdicts)
    if n < 2:
        return None
    counts = Counter(verdicts)
    agreeing = sum(c * (c - 1) for c in counts.values())
    return agreeing / (n * (n - 1))


def aggregate_judgments(
    results: list[JudgeResult],
    run_id: str = "",
    capsule_id: str | None = None,
    judges: list[str] | None = None,
) -> AggregatedJudgment:
    """Aggregate one item's JudgeResults into a single AggregatedJudgment.

    Majority-vote consensus, and the share of judge pairs that agree. A
    chance-corrected kappa needs several items (review eval-adapters-query-20:
    over one item it was 1.0 when the judges agreed and <= 0 otherwise), so
    ``inter_judge_agreement`` stays None here.
    """
    verdicts = [r.verdict for r in results]
    pass_count = verdicts.count("pass")
    fail_count = verdicts.count("fail")

    # A judge that failed (no score) might have said "fail": count it against a
    # pass, so one surviving judge cannot decide for the ones that raised.
    failed = sum(1 for r in results if r.verdict == "uncertain" and r.score is None)

    consensus: Literal["pass", "fail", "uncertain"]
    if pass_count > fail_count + failed:
        consensus = "pass"
    elif fail_count > pass_count:
        consensus = "fail"
    else:
        consensus = "uncertain"

    scores = [r.score for r in results if r.score is not None]
    consensus_score = sum(scores) / len(scores) if scores else None

    return AggregatedJudgment(
        run_id=run_id,
        capsule_id=capsule_id,
        judges=judges or [r.judge_id for r in results],
        results=results,
        consensus_verdict=consensus,
        consensus_score=consensus_score,
        inter_judge_agreement=None,
        raw_agreement=raw_agreement(verdicts),
        timestamp_utc=datetime.now(timezone.utc).isoformat(),
    )


class JudgeFramework:
    """Orchestrates multiple judges and aggregates results."""

    def __init__(
        self,
        judges: list[Any],
        *,
        kappa_threshold: float = 0.6,
    ) -> None:
        self.judges = judges
        self.kappa_threshold = kappa_threshold

    def evaluate(
        self,
        actual: str,
        expected: str | None = None,
        run_id: str | None = None,
        capsule_id: str | None = None,
    ) -> AggregatedJudgment:
        """Run all judges and aggregate results."""
        results: list[JudgeResult] = []
        for judge in self.judges:
            try:
                result = judge.judge(actual, expected)
                results.append(result)
            except Exception as exc:
                # Fail-open: record uncertain result so pipeline continues
                results.append(
                    JudgeResult(
                        judge_id=type(judge).__name__,
                        judge_type="rule",
                        verdict="uncertain",
                        score=None,
                        rationale=f"Judge failed: {exc}",
                        criteria="unknown",
                        actual_output=actual,
                        expected_output=expected,
                    )
                )

        return aggregate_judgments(
            results,
            run_id=run_id or "",
            capsule_id=capsule_id,
            judges=[type(j).__name__ for j in self.judges],
        )

    def check_kappa_gate(self, judgment: AggregatedJudgment) -> bool:
        """True when the judges agree at least ``kappa_threshold`` (for OPA gate integration).

        Uses the kappa when the judgment carries one (several items), else the
        raw pairwise agreement of a single item. A single judge has nothing to
        agree with and passes if it reached a verdict.

        False when no judge reached a verdict (no result, or every result is
        ``uncertain``, e.g. all judges raised or the endpoint was unreachable)
        or when the judgment names no judge: judges that all failed do not
        "agree".
        """
        if not judgment.judges or not judgment.results:
            return False
        if all(r.verdict == "uncertain" for r in judgment.results):
            return False
        if judgment.inter_judge_agreement is not None:
            return judgment.inter_judge_agreement >= self.kappa_threshold
        if judgment.raw_agreement is not None:
            return judgment.raw_agreement >= self.kappa_threshold
        return True  # one judge: no agreement requirement
