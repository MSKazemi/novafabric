"""Whether a suite's PASS verdict agrees with its own metrics.

``nova eval run`` and ``POST /api/eval/run`` share these checks, so the server
cannot report as passed a result the CLI fails.
"""

from __future__ import annotations

import math

from novafabric.evals.result import EvalResult


def metrics_contradicting_pass(result: EvalResult) -> list[str]:
    """Names of the metrics that contradict a passing overall verdict.

    The EvalResult schema defines ``passed`` as true only when every metric passes
    its threshold, but the verdict and the metrics are both written by the suite
    adapter (a container suite prints them from inside its image). A result that
    says ``passed: true`` while a metric says ``passed: false``, or whose value is
    not a finite number (NaN compares false with every threshold), cannot be read
    as a pass. Empty when the verdict is FAIL or every metric agrees with it.
    """
    if not result.passed:
        return []
    return [m.name for m in result.metrics if not m.passed or not math.isfinite(m.value)]


def inconsistent_metrics(result: EvalResult) -> list[str]:
    """Names of the metrics whose own ``passed`` flag disagrees with their value.

    The schema defines a metric's ``threshold`` as the minimum acceptable value and
    ``passed`` as ``value >= threshold``; the model has no lower-is-better field.
    Recomputed only when both numbers are finite: a non-finite value is caught by
    :func:`metrics_contradicting_pass`, a non-finite threshold by
    :func:`unverifiable_metrics`.
    """
    return [
        m.name
        for m in result.metrics
        if math.isfinite(m.value)
        and math.isfinite(m.threshold)
        and (m.value >= m.threshold) != m.passed
    ]


def unverifiable_metrics(result: EvalResult) -> list[str]:
    """Names of the metrics whose threshold is not a finite number.

    ``threshold`` is required by the schema, so a NaN or infinite one is a malformed
    metric, not a missing threshold: its ``passed`` flag cannot be checked, and an
    unchecked flag is never read as a pass.
    """
    return [m.name for m in result.metrics if not math.isfinite(m.threshold)]


def metric_problem(result: EvalResult) -> str | None:
    """Why *result* cannot be read as a PASS, naming the metrics; else ``None``."""
    names = dict.fromkeys(
        metrics_contradicting_pass(result)
        + inconsistent_metrics(result)
        + unverifiable_metrics(result)
    )
    if not result.passed or not names:
        return None
    return (
        "The suite reported PASS, but these metrics failed, are inconsistent or cannot "
        f"be checked: {', '.join(names)}. Treating the run as FAIL."
    )
