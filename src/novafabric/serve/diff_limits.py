"""How large a comparison ``GET /api/diff`` answers (issue #270).

The API refuses a comparison above either of two configurable limits.
``nova diff`` has neither.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

# Both runs together. Chosen so that a comparison inside both limits stayed under
# 512 MB of server memory at every record size and text measured
# (docs/ops/dashboard-scale.md): records decide for small ones, bytes for large
# ones and for text that Python holds at four bytes a character.
DEFAULT_MAX_DIFF_CALLS = 100_000
DEFAULT_MAX_DIFF_BYTES = 60_000_000
ENV_MAX_DIFF_CALLS = "NOVA_SERVE_MAX_DIFF_CALLS"
ENV_MAX_DIFF_BYTES = "NOVA_SERVE_MAX_DIFF_BYTES"


def _limit(explicit: int | None, env: str, default: int) -> int:
    if explicit is not None:
        return explicit
    raw = os.environ.get(env, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        logger.warning("%s=%r is not a positive whole number; using %d", env, raw, default)
        return default
    return value


def max_diff_calls(explicit: int | None = None) -> int:
    """The record limit: *explicit* (``--max-diff-calls``), else the environment."""
    return _limit(explicit, ENV_MAX_DIFF_CALLS, DEFAULT_MAX_DIFF_CALLS)


def max_diff_bytes(explicit: int | None = None) -> int:
    """The byte limit: *explicit* (``--max-diff-bytes``), else the environment."""
    return _limit(explicit, ENV_MAX_DIFF_BYTES, DEFAULT_MAX_DIFF_BYTES)


def too_large_detail(
    measure: str, limit: int, found: int | None, run_a: str, run_b: str
) -> str:
    """What a 413 says: which limit, how large the runs are, and what still works."""
    size = f"{found:,}" if found is not None else f"more than {limit:,}"
    if measure == "bytes":
        what = f"the model-call and tool-call files of these two runs hold {size} bytes"
        setting = f"nova serve --max-diff-bytes, or {ENV_MAX_DIFF_BYTES}"
    else:
        what = f"these two runs hold {size} model-call and tool-call records"
        setting = f"nova serve --max-diff-calls, or {ENV_MAX_DIFF_CALLS}"
    return (
        f"Not compared: {what}, above the API limit of {limit:,} {measure} ({setting}). "
        f"`nova diff {run_a} {run_b}` compares them without a limit."
    )
