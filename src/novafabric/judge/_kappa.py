from __future__ import annotations

from collections import Counter


class KappaInputError(ValueError):
    """The verdicts cannot give a kappa: nothing to compare, or a ragged item list."""


def compute_kappa(judgments: list[list[str]]) -> float:
    """Compute Fleiss' kappa for inter-judge agreement.

    This is Fleiss' kappa, with one pooled category distribution for every judge.
    For two judges it equals Scott's pi, **not** Cohen's kappa: Cohen's kappa
    takes each judge's own category distribution, so the two differ whenever the
    judges use the categories at different rates (one judge always ``pass``, the
    other always ``fail``: Cohen's kappa 0.0, this -1.0). Do not record it as a
    ``cohen_kappa`` calibration metric.

    Args:
        judgments: list of judge verdicts per item.
                   judgments[i] = [judge1_verdict, judge2_verdict, ...] for item i;
                   every item must carry the same number (>= 2) of verdicts.

    Returns:
        Fleiss' kappa (-1.0 to 1.0). 1.0 = perfect agreement, 0.0 = chance agreement.
        1.0 when every verdict is the same category.

    Raises:
        KappaInputError: when there is no item, an item has fewer than two
            verdicts (nothing to compare: no agreement value, perfect or
            otherwise), or the items carry different numbers of verdicts (the
            formula needs one count per item; dropping the extra verdicts would
            report agreement over ratings that were silently discarded).
    """
    if not judgments:
        raise KappaInputError("no items: there is no agreement to measure")

    n_raters = len(judgments[0])
    if any(len(item) != n_raters for item in judgments):
        sizes = sorted({len(item) for item in judgments})
        raise KappaInputError(
            f"every item needs the same number of verdicts, got {sizes}"
        )
    if n_raters < 2:
        raise KappaInputError(
            f"each item has {n_raters} verdict(s): agreement needs at least two judges"
        )

    valid = judgments
    n_items = len(valid)

    # Collect all categories
    all_labels: list[str] = []
    for item in valid:
        all_labels.extend(item)
    categories = sorted(set(all_labels))

    if len(categories) <= 1:
        # All labels identical — perfect agreement
        return 1.0

    # Observed agreement: fraction of pairs within each item that agree
    # Using the standard multi-rater Fleiss kappa formula for n raters per item.
    # For two raters this equals Scott's pi (pooled marginals), not Cohen's kappa.
    #
    # P_o = (1/n) * sum_i [ (1 / (k*(k-1))) * sum_j (n_ij * (n_ij - 1)) ]
    # where n is number of items, k is number of raters, n_ij is count of category j for item i

    p_o_sum = 0.0
    category_totals: Counter[str] = Counter()

    for item in valid:
        counts: Counter[str] = Counter(item)
        for cat in categories:
            c = counts[cat]
            p_o_sum += c * (c - 1)
            category_totals[cat] += c

    k = n_raters
    p_o = p_o_sum / (n_items * k * (k - 1)) if n_items * k * (k - 1) > 0 else 1.0

    # Expected agreement: sum_j p_j^2 where p_j is marginal probability of category j
    total_ratings = n_items * k
    p_e = sum(
        (category_totals[cat] / total_ratings) ** 2 for cat in categories
    )

    if p_e >= 1.0:
        # All raters assigned the same category — perfect agreement
        return 1.0

    kappa = (p_o - p_e) / (1.0 - p_e)
    return float(kappa)


def interpret_kappa(kappa: float) -> str:
    """Return a human-readable interpretation."""
    if kappa > 0.8:
        return "almost perfect agreement"
    elif kappa > 0.6:
        return "substantial agreement"
    elif kappa > 0.4:
        return "moderate agreement"
    elif kappa > 0.2:
        return "fair agreement"
    elif kappa > 0.0:
        return "slight agreement"
    else:
        return "no agreement"
