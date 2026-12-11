from __future__ import annotations

import pytest

from novafabric.judge._kappa import KappaInputError, compute_kappa, interpret_kappa


class TestComputeKappa:
    def test_perfect_agreement_all_pass(self) -> None:
        """All judges vote 'pass' → kappa = 1.0."""
        judgments = [["pass", "pass", "pass"]]
        result = compute_kappa(judgments)
        assert result == pytest.approx(1.0)

    def test_perfect_agreement_all_fail(self) -> None:
        """All judges vote 'fail' → kappa = 1.0."""
        judgments = [["fail", "fail", "fail"]]
        result = compute_kappa(judgments)
        assert result == pytest.approx(1.0)

    def test_no_agreement_half_pass_half_fail(self) -> None:
        """Two judges: one always pass, one always fail across many items → kappa near 0."""
        # 4 items: judge1 always pass, judge2 always fail
        # Observed agreement = 0, expected agreement = p_pass^2 + p_fail^2 = 0.25 + 0.25 = 0.5
        # kappa = (0 - 0.5) / (1 - 0.5) = -1.0
        judgments = [
            ["pass", "fail"],
            ["pass", "fail"],
            ["pass", "fail"],
            ["pass", "fail"],
        ]
        result = compute_kappa(judgments)
        assert result == pytest.approx(-1.0)

    def test_two_raters_exact_agreement(self) -> None:
        """Two raters agree on every item."""
        judgments = [
            ["pass", "pass"],
            ["fail", "fail"],
            ["pass", "pass"],
        ]
        result = compute_kappa(judgments)
        assert result == pytest.approx(1.0)

    def test_single_item_two_raters_disagree(self) -> None:
        """Single item, two raters disagree: pass vs fail."""
        judgments = [["pass", "fail"]]
        # Observed P_o = 0
        # p_pass = 0.5, p_fail = 0.5 → P_e = 0.5
        # kappa = (0 - 0.5) / (1 - 0.5) = -1.0
        result = compute_kappa(judgments)
        assert result == pytest.approx(-1.0)

    def test_single_judge_per_item_is_refused(self) -> None:
        """One judge per item compares nothing: no kappa, not a perfect 1.0."""
        judgments = [["pass"], ["fail"], ["pass"]]
        with pytest.raises(KappaInputError, match="at least two judges"):
            compute_kappa(judgments)

    def test_empty_judgments_are_refused(self) -> None:
        """No items → no agreement value (it used to be 1.0)."""
        with pytest.raises(KappaInputError, match="no items"):
            compute_kappa([])

    def test_items_with_no_verdicts_are_refused(self) -> None:
        with pytest.raises(KappaInputError):
            compute_kappa([[], []])

    def test_ragged_items_are_refused_not_truncated(self) -> None:
        """A third verdict on one item was silently dropped to fit the shortest item."""
        judgments = [["pass", "fail", "fail"], ["pass", "pass"]]
        with pytest.raises(KappaInputError, match=r"same number of verdicts, got \[2, 3\]"):
            compute_kappa(judgments)

    def test_an_item_with_one_verdict_among_pairs_is_refused(self) -> None:
        """It was filtered out silently; the caller now learns its data is ragged."""
        with pytest.raises(KappaInputError):
            compute_kappa([["pass", "pass"], ["fail"]])

    def test_the_error_is_a_value_error(self) -> None:
        assert issubclass(KappaInputError, ValueError)

    def test_two_judges_give_scotts_pi_not_cohens_kappa(self) -> None:
        """Judge A always passes; judge B passes 3 of 4.

        Cohen's kappa (per-judge marginals): p_o = 0.75, p_e = 1*0.75 + 0*0.25 = 0.75 → 0.0.
        Fleiss / Scott's pi (pooled marginals): p_e = (7/8)^2 + (1/8)^2 = 50/64 → -1/7.
        """
        judgments = [
            ["pass", "pass"],
            ["pass", "pass"],
            ["pass", "pass"],
            ["pass", "fail"],
        ]
        result = compute_kappa(judgments)
        assert result == pytest.approx(-1 / 7)
        assert result != pytest.approx(0.0)

    def test_kappa_with_three_classes(self) -> None:
        """Uncertain is a valid third class; kappa handles it gracefully."""
        # 3 items, 2 raters
        judgments = [
            ["pass", "pass"],
            ["fail", "uncertain"],
            ["uncertain", "uncertain"],
        ]
        result = compute_kappa(judgments)
        # kappa must be in [-1, 1]
        assert -1.0 <= result <= 1.0

    def test_kappa_single_judge_list_input(self) -> None:
        """Single judge across multiple items (one-element lists) → refused."""
        judgments = [["pass"], ["pass"], ["fail"]]
        with pytest.raises(KappaInputError):
            compute_kappa(judgments)

    def test_kappa_moderate_agreement(self) -> None:
        """Two judges mostly agreeing → kappa between 0 and 1."""
        judgments = [
            ["pass", "pass"],
            ["pass", "pass"],
            ["fail", "fail"],
            ["pass", "fail"],  # one disagreement
        ]
        result = compute_kappa(judgments)
        assert 0.0 < result < 1.0


class TestInterpretKappa:
    def test_almost_perfect(self) -> None:
        assert interpret_kappa(0.9) == "almost perfect agreement"

    def test_substantial(self) -> None:
        assert interpret_kappa(0.7) == "substantial agreement"

    def test_moderate(self) -> None:
        assert interpret_kappa(0.5) == "moderate agreement"

    def test_fair(self) -> None:
        assert interpret_kappa(0.3) == "fair agreement"

    def test_slight(self) -> None:
        assert interpret_kappa(0.1) == "slight agreement"

    def test_no_agreement(self) -> None:
        assert interpret_kappa(0.0) == "no agreement"

    def test_negative_kappa(self) -> None:
        assert interpret_kappa(-0.5) == "no agreement"
