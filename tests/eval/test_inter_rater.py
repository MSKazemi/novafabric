"""Inter-rater agreement over human scores (ADR-0154 D4 / NF-224).

The reference values come from Krippendorff's worked example ("Computing
Krippendorff's Alpha-Reliability", 2011): four raters, twelve units, missing
ratings; alpha is 0.743 nominal and 0.849 interval. The exact fractions are
1 - 312/1216 and 1 - 676/4480.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from novafabric.eval.integrity.inter_rater import (
    HONESTY_LINE,
    RELIABLE_MIN,
    TENTATIVE_MIN,
    ReliabilityTier,
    build_inter_rater_report,
    krippendorff_alpha,
    rater_ref,
    reliability_tier,
)
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType, read_scores

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "inter-rater"

# Krippendorff (2011): rows are raters A-D, columns units 1-12, None = not rated.
_K = [
    [1, 2, 3, 3, 2, 1, 4, 1, 2, None, None, None],
    [1, 2, 3, 3, 2, 2, 4, 1, 2, 5, None, 3],
    [None, 3, 3, 3, 2, 3, 4, 2, 2, 5, 1, None],
    [1, 2, 3, 3, 2, 4, 4, 1, 2, 5, 1, None],
]


def _units(as_text: bool = False) -> list[list[float | str]]:
    units: list[list[float | str]] = []
    for col in range(12):
        values = [row[col] for row in _K if row[col] is not None]
        units.append([str(v) if as_text else float(v) for v in values if v is not None])
    return units


_ULID_STEM = "01J8AY7M7QM4YZ2K7N9DPB"


def _score(
    n: int,
    subject: int,
    rater: str,
    value: bool | float | str,
    *,
    name: str = "helpful",
    source: ScoreSource = ScoreSource.HUMAN,
    supersedes: int | None = None,
) -> Score:
    if isinstance(value, bool):
        value_type = ScoreValueType.BOOLEAN
    elif isinstance(value, str):
        value_type = ScoreValueType.CATEGORICAL
    else:
        value_type = ScoreValueType.NUMERIC
    return Score(
        score_id=f"{_ULID_STEM}{n:04d}",
        subject="sha256:" + f"{subject:x}" * 64,
        name=name,
        value=value,
        value_type=value_type,
        source=source,
        evaluator_id=rater,
        eval_card_digest="sha256:" + "c" * 64,
        supersedes=None if supersedes is None else f"{_ULID_STEM}{supersedes:04d}",
    )


# ------------------------------------------------------------------ coefficient


class TestKrippendorffAlpha:
    def test_reference_nominal(self) -> None:
        assert krippendorff_alpha(_units(as_text=True), "nominal") == pytest.approx(
            1 - 312 / 1216
        )

    def test_reference_interval(self) -> None:
        assert krippendorff_alpha(_units(), "interval") == pytest.approx(1 - 676 / 4480)

    def test_reference_rounds_to_the_published_values(self) -> None:
        assert round(krippendorff_alpha(_units(as_text=True), "nominal") or 0, 3) == 0.743
        assert round(krippendorff_alpha(_units(), "interval") or 0, 3) == 0.849

    def test_perfect_agreement_with_variation_is_one(self) -> None:
        units = [[True, True], [False, False], [True, True]]
        assert krippendorff_alpha(units, "nominal") == pytest.approx(1.0)

    def test_systematic_disagreement_is_negative(self) -> None:
        # n=4, observed 4, expected 16-8=8 -> 1 - 3*4/8 = -0.5
        assert krippendorff_alpha([[True, False], [False, True]], "nominal") == pytest.approx(
            -0.5
        )

    def test_no_variation_is_undefined_not_perfect(self) -> None:
        assert krippendorff_alpha([[3.0, 3.0], [3.0, 3.0, 3.0]], "interval") is None
        assert krippendorff_alpha([["a", "a"]], "nominal") is None

    def test_no_pairable_unit_is_undefined(self) -> None:
        assert krippendorff_alpha([[1.0], [2.0]], "interval") is None
        assert krippendorff_alpha([], "nominal") is None

    def test_single_rated_units_do_not_change_the_value(self) -> None:
        base = [[1.0, 2.0], [3.0, 3.0], [4.0, 5.0]]
        with_singles = [*base, [9.0], [-7.0]]
        assert krippendorff_alpha(with_singles, "interval") == krippendorff_alpha(
            base, "interval"
        )

    def test_interval_is_shift_invariant(self) -> None:
        base = [[1.0, 2.0], [3.0, 3.5], [4.0, 5.0]]
        shifted = [[v + 1e6 for v in u] for u in base]
        assert krippendorff_alpha(shifted, "interval") == pytest.approx(
            krippendorff_alpha(base, "interval"), abs=1e-9
        )

    def test_interval_refuses_non_numeric_ratings(self) -> None:
        with pytest.raises(ValueError, match="numeric"):
            krippendorff_alpha([["a", "b"]], "interval")
        with pytest.raises(ValueError, match="numeric"):
            krippendorff_alpha([[True, False]], "interval")

    def test_unknown_metric_is_refused(self) -> None:
        with pytest.raises(ValueError, match="unknown metric"):
            krippendorff_alpha([[1.0, 2.0]], "ratio")  # type: ignore[arg-type]


class TestTier:
    @pytest.mark.parametrize(
        ("alpha", "tier"),
        [
            (1.0, ReliabilityTier.RELIABLE),
            (RELIABLE_MIN, ReliabilityTier.RELIABLE),
            (0.7999, ReliabilityTier.TENTATIVE),
            (TENTATIVE_MIN, ReliabilityTier.TENTATIVE),
            (0.6699, ReliabilityTier.UNRELIABLE),
            (0.0, ReliabilityTier.UNRELIABLE),
            (-0.5, ReliabilityTier.UNRELIABLE),
        ],
    )
    def test_bands(self, alpha: float, tier: ReliabilityTier) -> None:
        assert reliability_tier(alpha) is tier


def test_rater_ref_is_a_sha256_digest_of_the_id() -> None:
    expected = "sha256:" + hashlib.sha256(b"alice@example.org").hexdigest()
    assert rater_ref("alice@example.org") == expected


# ----------------------------------------------------------------------- report


class TestReport:
    def test_golden_fixture(self) -> None:
        scores = read_scores(FIXTURES / "valid" / "scores.jsonl")
        report = build_inter_rater_report(scores)
        assert report.human_scores == 19
        assert report.other_scores_ignored == 1
        assert report.superseded_ignored == 1
        by_name = {c.name: c for c in report.criteria}
        assert list(by_name) == ["helpful", "quality", "tone"]

        helpful = by_name["helpful"]
        assert helpful.metric == "nominal"
        assert helpful.value == pytest.approx(1 - 20 / 56)
        assert helpful.reliability_tier is ReliabilityTier.UNRELIABLE
        assert (helpful.rater_count, helpful.n_items, helpful.n_ratings) == (3, 4, 11)
        assert helpful.single_rated_items == 0

        quality = by_name["quality"]
        assert quality.metric == "interval"
        assert quality.value == pytest.approx(1 - 10 / 82)  # the correction counts
        assert quality.reliability_tier is ReliabilityTier.RELIABLE
        assert (quality.rater_count, quality.n_items, quality.n_ratings) == (2, 3, 6)

        tone = by_name["tone"]
        assert tone.value is None
        assert tone.reliability_tier is None
        assert tone.single_rated_items == 1
        assert tone.reason == "no item was scored by two or more raters"

    def test_golden_invalid_fixture_is_refused_by_the_reader(self) -> None:
        with pytest.raises(ValueError, match="invalid Score record"):
            read_scores(FIXTURES / "invalid" / "scores.jsonl")

    def test_no_rater_id_appears_in_the_report(self) -> None:
        scores = read_scores(FIXTURES / "valid" / "scores.jsonl")
        text = json.dumps(build_inter_rater_report(scores).model_dump(mode="json"))
        for rater in ("alice@example.org", "bob@example.org", "chen@example.org"):
            assert rater not in text
        assert rater_ref("alice@example.org") in text

    def test_judge_scores_are_not_raters(self) -> None:
        scores = [
            _score(1, 1, "alice", True),
            _score(2, 1, "judge", False, source=ScoreSource.JUDGE),
        ]
        report = build_inter_rater_report(scores)
        assert report.other_scores_ignored == 1
        assert report.criteria[0].rater_count == 1
        assert report.criteria[0].value is None

    def test_mixed_value_types_are_refused_per_criterion(self) -> None:
        scores = [
            _score(1, 1, "alice", True),
            _score(2, 1, "bob", 1.0),
            _score(3, 1, "alice", 2.0, name="other"),
            _score(4, 1, "bob", 2.5, name="other"),
        ]
        report = build_inter_rater_report(scores)
        mixed, other = report.criteria
        assert mixed.name == "helpful"
        assert mixed.value is None
        assert mixed.value_type is None
        assert mixed.metric is None
        assert mixed.reason is not None and "mix value types" in mixed.reason
        assert other.name == "other"
        assert other.metric == "interval"

    def test_no_variation_has_no_value_and_no_tier(self) -> None:
        scores = [
            _score(1, 1, "alice", True),
            _score(2, 1, "bob", True),
            _score(3, 2, "alice", True),
            _score(4, 2, "bob", True),
        ]
        crit = build_inter_rater_report(scores).criteria[0]
        assert crit.value is None
        assert crit.reliability_tier is None
        assert crit.reason is not None and "undefined" in crit.reason
        assert crit.n_items == 2

    def test_repeated_rating_by_one_rater_counts_once_and_is_reported(self) -> None:
        scores = [
            _score(1, 1, "alice", True),
            _score(2, 1, "alice", False),
            _score(3, 1, "bob", False),
            _score(4, 2, "alice", True),
            _score(5, 2, "bob", True),
        ]
        crit = build_inter_rater_report(scores).criteria[0]
        assert crit.duplicate_ratings_ignored == 1
        assert crit.n_ratings == 4
        assert crit.value == pytest.approx(1.0)  # alice's last rating agrees with bob

    def test_correction_replaces_the_superseded_rating(self) -> None:
        scores = [
            _score(1, 1, "alice", True),
            _score(2, 1, "bob", False),
            _score(3, 2, "alice", False),
            _score(4, 2, "bob", False),
            _score(5, 1, "bob", True, supersedes=2),
        ]
        report = build_inter_rater_report(scores)
        assert report.superseded_ignored == 1
        crit = report.criteria[0]
        assert crit.duplicate_ratings_ignored == 0
        assert crit.value == pytest.approx(1.0)

    def test_name_filter_keeps_counts_for_every_record(self) -> None:
        scores = [
            _score(1, 1, "alice", True),
            _score(2, 1, "alice", 1.0, name="quality"),
        ]
        report = build_inter_rater_report(scores, name="quality")
        assert [c.name for c in report.criteria] == ["quality"]
        assert report.human_scores == 2

    def test_unknown_name_gives_no_criteria(self) -> None:
        report = build_inter_rater_report([_score(1, 1, "alice", True)], name="absent")
        assert report.criteria == []

    def test_empty_input(self) -> None:
        report = build_inter_rater_report([])
        assert report.human_scores == 0
        assert report.criteria == []

    def test_imported_ratings_are_counted_apart(self) -> None:
        imported = [
            _score(n, subject, "mlflow:human:x", value).model_copy(
                update={"external_ref": f"mlflow:tr-1/{n}"}
            )
            for n, subject, value in ((3, 1, True), (4, 2, False))
        ]
        own = [_score(1, 1, "a", True), _score(2, 2, "a", False)]

        report = build_inter_rater_report([*own, *imported])

        assert (report.human_scores, report.imported_human_scores) == (4, 2)
        assert (report.criteria[0].n_ratings, report.criteria[0].imported_ratings) == (4, 2)
        alone = build_inter_rater_report(own)
        assert (alone.imported_human_scores, alone.criteria[0].imported_ratings) == (0, 0)

    def test_report_carries_the_honesty_line(self) -> None:
        dumped = build_inter_rater_report([]).model_dump(mode="json")
        assert dumped["honesty_line"] == HONESTY_LINE
        assert dumped["coefficient"] == "krippendorff_alpha"
