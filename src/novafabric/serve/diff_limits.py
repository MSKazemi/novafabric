"""How large a comparison ``GET /api/diff`` answers (issue #270).

The API refuses a comparison above a configurable number of model-call and
tool-call records. ``nova diff`` has no such limit.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

#: Records of both runs together (measurements: docs/ops/dashboard-scale.md).
DEFAULT_MAX_DIFF_CALLS = 100_000
ENV_MAX_DIFF_CALLS = "NOVA_SERVE_MAX_DIFF_CALLS"


def max_diff_calls(explicit: int | None = None) -> int:
    """The cap: *explicit* (``nova serve --max-diff-calls``), else the environment."""
    if explicit is not None:
        return explicit
    raw = os.environ.get(ENV_MAX_DIFF_CALLS, "").strip()
    if not raw:
        return DEFAULT_MAX_DIFF_CALLS
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        logger.warning(
            "%s=%r is not a positive whole number; using %d",
            ENV_MAX_DIFF_CALLS, raw, DEFAULT_MAX_DIFF_CALLS,
        )
        return DEFAULT_MAX_DIFF_CALLS
    return value


def too_large_detail(total: int, limit: int, run_a: str, run_b: str) -> str:
    """What a 413 says: how large, what the limit is, and what still works."""
    return (
        f"Not compared: these two runs hold {total:,} model-call and tool-call records, above the "
        f"API limit of {limit:,} (nova serve --max-diff-calls, or {ENV_MAX_DIFF_CALLS}). "
        f"`nova diff {run_a} {run_b}` compares them without a limit."
    )
