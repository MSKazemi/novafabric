"""How large a comparison ``GET /api/diff`` answers (issue #270).

A shared server refuses a comparison above either of two configurable limits.
They are on by default except on a server only this machine reaches, which like
``nova diff`` has a limit only when one is set.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping

from novafabric.serve.auth import PROXY_HEADERS, oidc_configured

logger = logging.getLogger(__name__)

# Both runs together. Chosen so that a comparison inside both limits stayed under
# 512 MB of server memory at every record size and text measured
# (docs/ops/dashboard-scale.md): records decide for small ones, bytes for large
# ones and for text that Python holds at four bytes a character.
DEFAULT_MAX_DIFF_CALLS = 100_000
DEFAULT_MAX_DIFF_BYTES = 60_000_000
ENV_MAX_DIFF_CALLS = "NOVA_SERVE_MAX_DIFF_CALLS"
ENV_MAX_DIFF_BYTES = "NOVA_SERVE_MAX_DIFF_BYTES"


def _limit(explicit: int | None, env: str, default: int, shared: bool) -> int | None:
    if explicit is not None:
        return explicit
    raw = os.environ.get(env, "").strip()
    if not raw:
        return default if shared else None
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        # Somebody meant to set a limit, so it is not dropped to none.
        logger.warning("%s=%r is not a positive whole number; using %d", env, raw, default)
        return default
    return value


def max_diff_calls(explicit: int | None = None, *, shared: bool = True) -> int | None:
    """The record limit: *explicit* (``--max-diff-calls``), else the environment.

    With neither set, the default on a *shared* server and ``None`` on a local one.
    """
    return _limit(explicit, ENV_MAX_DIFF_CALLS, DEFAULT_MAX_DIFF_CALLS, shared)


def max_diff_bytes(explicit: int | None = None, *, shared: bool = True) -> int | None:
    """The byte limit: *explicit* (``--max-diff-bytes``), else the environment."""
    return _limit(explicit, ENV_MAX_DIFF_BYTES, DEFAULT_MAX_DIFF_BYTES, shared)


def is_shared_server(*, loopback_bind: bool) -> bool:
    """True unless only this machine reaches the server and no OIDC is configured.

    A token does not tell the two apart: ``nova serve`` always requires one.
    """
    return not loopback_bind or oidc_configured()


def read_bounds(
    configured: tuple[int | None, int | None], *, shared: bool, headers: Mapping[str, str]
) -> tuple[int, int] | None:
    """The record and byte bounds of one request; ``None`` when it has none.

    *configured* is what was set explicitly. A request carrying a proxy header gets
    the defaults too: its caller is not provably on this machine.
    """
    calls, size = configured
    if shared or any(header in headers for header in PROXY_HEADERS):
        calls = DEFAULT_MAX_DIFF_CALLS if calls is None else calls
        size = DEFAULT_MAX_DIFF_BYTES if size is None else size
    if calls is None and size is None:
        return None
    return (
        sys.maxsize if calls is None else calls,
        sys.maxsize if size is None else size,
    )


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
