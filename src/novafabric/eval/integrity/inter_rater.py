"""Human inter-rater reliability over a capsule's scores (ADR-0154 D4 / NF-224, first slice).

How far do the human raters of one criterion agree, beyond chance? This module answers it from
the ``source: human`` records of a capsule's ``scores.jsonl`` (ADR-0099 / ADR-0118), with
Krippendorff's alpha — the coefficient that takes any number of raters and items that not every
rater scored. ``nominal`` distance is used for boolean and categorical scores, ``interval``
distance for numeric ones.

Reliability tiers follow the ADR-0154 bands: alpha >= 0.80 ``reliable``, 0.67 to under 0.80
``tentative``, below 0.67 ``unreliable``.

What it does not claim:

- **No value when agreement cannot be measured.** Fewer than two raters on any item, or every
  rating identical (no variation, so agreement cannot be told apart from chance), gives
  ``value: null`` with a named ``reason`` and no tier — never a fabricated 1.0 or "reliable".
- **No rater identity.** Raters appear only as ``sha256:`` digests of their ``evaluator_id``
  (``rater_refs``); the report never prints the id itself. The digest is unkeyed: it hides the id
  from a reader of the report, not from someone who can guess it (the capsule's own
  ``scores.jsonl`` holds the ids in clear anyway).
- **Report only.** Nothing is written to the capsule. The ``facets.inter_rater`` facet the ADR
  describes needs a registered facet and stays future design.

Corrections (ADR-0119 ``supersedes``) are honoured: a superseded record is dropped and its
correction counts. When one rater has several un-superseded ratings of the same item, the last one
in the log counts and the others are counted in ``duplicate_ratings_ignored``.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from collections.abc import Iterable, Sequence
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from novafabric.eval.scores import Score, ScoreSource, ScoreValueType, effective_scores

#: The evaluation-integrity honesty line the NF-221-230 spec makes normative. A model
#: field, not a CLI-only print, so ``--json`` carries it too.
HONESTY_LINE: str = (
    "NovaFabric computes agreement from the human scores recorded in the capsule. It does "
    "not check who the raters are or how they scored, and it does not run the eval."
)

COEFFICIENT: Literal["krippendorff_alpha"] = "krippendorff_alpha"

#: ADR-0154 D4 reliability bands (alpha).
RELIABLE_MIN = 0.80
TENTATIVE_MIN = 0.67

Metric = Literal["nominal", "interval"]
Rating = bool | float | str


class ReliabilityTier(str, Enum):
    RELIABLE = "reliable"
    TENTATIVE = "tentative"
    UNRELIABLE = "unreliable"


class CriterionAgreement(BaseModel):
    """Agreement among the human raters of one score criterion (``Score.name``)."""

    name: str
    #: The criterion's value type; ``None`` when its scores mix types.
    value_type: ScoreValueType | None
    metric: Metric | None
    coefficient: Literal["krippendorff_alpha"] = COEFFICIENT
    #: Krippendorff's alpha; ``None`` when it cannot be computed (see ``reason``).
    value: float | None
    reliability_tier: ReliabilityTier | None
    rater_count: int = Field(ge=0)
    rater_refs: list[str]
    #: Items rated by two or more raters — the only ones alpha uses.
    n_items: int = Field(ge=0)
    #: Ratings on those items.
    n_ratings: int = Field(ge=0)
    single_rated_items: int = Field(ge=0)
    duplicate_ratings_ignored: int = Field(ge=0)
    #: Records of this criterion that were imported from another tool.
    imported_ratings: int = Field(default=0, ge=0)
    reason: str | None = None


class InterRaterReport(BaseModel):
    """Per-criterion inter-rater agreement over one capsule's human scores."""

    coefficient: Literal["krippendorff_alpha"] = COEFFICIENT
    human_scores: int = Field(ge=0)
    other_scores_ignored: int = Field(ge=0)
    superseded_ignored: int = Field(ge=0)
    #: Of ``human_scores``: imported, so ``human`` is another tool's word.
    imported_human_scores: int = Field(default=0, ge=0)
    criteria: list[CriterionAgreement]
    honesty_line: str = HONESTY_LINE


def rater_ref(evaluator_id: str) -> str:
    """Pseudonymous reference for a rater: ``sha256:`` of the UTF-8 ``evaluator_id``."""
    return "sha256:" + hashlib.sha256(evaluator_id.encode("utf-8")).hexdigest()


def reliability_tier(alpha: float) -> ReliabilityTier:
    """The ADR-0154 D4 band for *alpha*."""
    if alpha >= RELIABLE_MIN:
        return ReliabilityTier.RELIABLE
    if alpha >= TENTATIVE_MIN:
        return ReliabilityTier.TENTATIVE
    return ReliabilityTier.UNRELIABLE


def _nominal_alpha(units: Sequence[Sequence[Rating]]) -> float | None:
    # alpha = 1 - (n - 1) * sum_u D_u / (n^2 - sum_c n_c^2), with D_u the number of
    # disagreeing ordered pairs in unit u divided by (m_u - 1).
    totals: Counter[Rating] = Counter()
    observed = 0.0
    n = 0
    for unit in units:
        m = len(unit)
        counts = Counter(unit)
        totals.update(counts)
        n += m
        observed += (m * m - sum(c * c for c in counts.values())) / (m - 1)
    expected = n * n - sum(c * c for c in totals.values())
    if expected <= 0:
        return None
    return 1.0 - (n - 1) * observed / expected


def _interval_alpha(units: Sequence[Sequence[float]]) -> float | None:
    # Same formula with squared differences; sum over ordered pairs of (a - b)^2 is
    # 2 * (m * sum(x^2) - sum(x)^2). Values are centred first for numerical stability.
    flat = [v for unit in units for v in unit]
    n = len(flat)
    mean = math.fsum(flat) / n
    observed = 0.0
    for unit in units:
        m = len(unit)
        centred = [v - mean for v in unit]
        spread = m * math.fsum(c * c for c in centred) - math.fsum(centred) ** 2
        observed += 2.0 * spread / (m - 1)
    centred_all = [v - mean for v in flat]
    expected = 2.0 * (n * math.fsum(c * c for c in centred_all) - math.fsum(centred_all) ** 2)
    if expected <= 0:
        return None
    return 1.0 - (n - 1) * observed / expected


def krippendorff_alpha(
    units: Iterable[Sequence[Rating]], metric: Metric
) -> float | None:
    """Krippendorff's alpha over *units* (one sequence of ratings per item).

    Units with fewer than two ratings are not pairable and are skipped. Returns ``None``
    when no unit is pairable or when the pairable ratings show no variation at all
    (expected disagreement is zero, so alpha is undefined).
    """
    pairable = [list(unit) for unit in units if len(unit) >= 2]
    if not pairable:
        return None
    if metric == "nominal":
        return _nominal_alpha(pairable)
    if metric == "interval":
        numeric: list[list[float]] = []
        for unit in pairable:
            if any(isinstance(v, (bool, str)) for v in unit):
                raise ValueError("interval alpha needs numeric ratings")
            numeric.append([float(v) for v in unit])
        return _interval_alpha(numeric)
    raise ValueError(f"unknown metric {metric!r}")


def _metric_for(value_type: ScoreValueType) -> Metric:
    return "interval" if value_type is ScoreValueType.NUMERIC else "nominal"


def _criterion(name: str, scores: Sequence[Score]) -> CriterionAgreement:
    # item (subject_kind, subject) -> evaluator_id -> rating; later records win.
    ratings: dict[tuple[str, str], dict[str, Rating]] = {}
    duplicates = 0
    raters: set[str] = set()
    for score in scores:
        by_rater = ratings.setdefault((score.subject_kind, score.subject), {})
        if score.evaluator_id in by_rater:
            duplicates += 1
        by_rater[score.evaluator_id] = score.value
        raters.add(score.evaluator_id)

    units = [list(by_rater.values()) for by_rater in ratings.values()]
    pairable = [unit for unit in units if len(unit) >= 2]

    def result(
        value_type: ScoreValueType | None,
        metric: Metric | None,
        alpha: float | None,
        reason: str | None,
    ) -> CriterionAgreement:
        return CriterionAgreement(
            name=name,
            value_type=value_type,
            metric=metric,
            value=alpha,
            reliability_tier=None if alpha is None else reliability_tier(alpha),
            rater_count=len(raters),
            rater_refs=sorted(rater_ref(r) for r in raters),
            n_items=len(pairable),
            n_ratings=sum(len(unit) for unit in pairable),
            single_rated_items=len(units) - len(pairable),
            duplicate_ratings_ignored=duplicates,
            imported_ratings=sum(score.imported for score in scores),
            reason=reason,
        )

    types = {score.value_type for score in scores}
    if len(types) != 1:
        shown = ", ".join(sorted(t.value for t in types))
        return result(
            None,
            None,
            None,
            f"the scores of this criterion mix value types ({shown}); "
            "agreement needs one scale",
        )
    value_type = types.pop()
    metric = _metric_for(value_type)
    if not pairable:
        return result(
            value_type, metric, None, "no item was scored by two or more raters"
        )
    alpha = krippendorff_alpha(pairable, metric)
    if alpha is None:
        return result(
            value_type,
            metric,
            None,
            "every rating has the same value, so agreement cannot be told "
            "apart from chance and alpha is undefined",
        )
    return result(value_type, metric, alpha, None)


def build_inter_rater_report(
    scores: Sequence[Score], *, name: str | None = None
) -> InterRaterReport:
    """Agreement per criterion over the human records in *scores* (log order).

    *name* limits the report to one criterion; the counts at the top still cover
    every record.
    """
    humans = [s for s in scores if s.source is ScoreSource.HUMAN]
    effective = [s for s in effective_scores(scores) if s.source is ScoreSource.HUMAN]

    by_name: dict[str, list[Score]] = {}
    for score in effective:
        by_name.setdefault(score.name, []).append(score)
    names = sorted(by_name) if name is None else [n for n in sorted(by_name) if n == name]

    return InterRaterReport(
        human_scores=len(humans),
        other_scores_ignored=len(scores) - len(humans),
        superseded_ignored=len(humans) - len(effective),
        imported_human_scores=sum(s.imported for s in humans),
        criteria=[_criterion(n, by_name[n]) for n in names],
    )
