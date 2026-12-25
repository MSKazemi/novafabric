"""How large a comparison ``GET /api/diff`` answers (issue #270).

A shared server refuses a comparison above any of five configurable limits, and
answers a limited number of comparisons at once. These limits are on by default
except on a server only this machine reaches, which like ``nova diff`` has a
limit only when one is set.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from novafabric._command_line import Word, gap, nova_command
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

# Limits on what is parsed: the number of values, how deeply they nest, and the
# two manifests. novafabric.diff._shape says how a value is
# counted. The value default admits 100,000 small records; it is measured in
# docs/ops/dashboard-scale.md.
DEFAULT_MAX_DIFF_VALUES = 2_400_000
DEFAULT_MAX_DIFF_DEPTH = 100
DEFAULT_MAX_DIFF_MANIFEST_BYTES = 4_000_000
ENV_MAX_DIFF_VALUES = "NOVA_SERVE_MAX_DIFF_VALUES"
ENV_MAX_DIFF_DEPTH = "NOVA_SERVE_MAX_DIFF_DEPTH"
ENV_MAX_DIFF_MANIFEST_BYTES = "NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES"

# Comparisons built at once. Further requests are refused, not queued.
DEFAULT_MAX_DIFF_CONCURRENCY = 2
ENV_MAX_DIFF_CONCURRENCY = "NOVA_SERVE_MAX_DIFF_CONCURRENCY"
#: Seconds a refused caller is told to wait (``Retry-After``).
DIFF_RETRY_AFTER_S = 5
#: A paged read of a run keeps one page, and reads record files of at most this
#: many times the byte limit.
PAGED_READ_FACTOR = 10

#: What was set explicitly, in the order of ``ReadLimits``' fields.
Configured = tuple[int | None, int | None, int | None, int | None, int | None]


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


def max_diff_values(explicit: int | None = None, *, shared: bool = True) -> int | None:
    """The value limit: *explicit* (``--max-diff-values``), else the environment."""
    return _limit(explicit, ENV_MAX_DIFF_VALUES, DEFAULT_MAX_DIFF_VALUES, shared)


def max_diff_depth(explicit: int | None = None, *, shared: bool = True) -> int | None:
    """The nesting limit: *explicit* (``--max-diff-depth``), else the environment."""
    return _limit(explicit, ENV_MAX_DIFF_DEPTH, DEFAULT_MAX_DIFF_DEPTH, shared)


def max_diff_manifest_bytes(explicit: int | None = None, *, shared: bool = True) -> int | None:
    """The size limit of ``capsule.yaml``/``env.lock`` (``--max-diff-manifest-bytes``)."""
    return _limit(
        explicit, ENV_MAX_DIFF_MANIFEST_BYTES, DEFAULT_MAX_DIFF_MANIFEST_BYTES, shared
    )


def is_shared_server(*, loopback_bind: bool, listed_hosts: bool = False) -> bool:
    """True unless only this machine reaches the server.

    It is shared when it binds beyond loopback, has OIDC configured, or lists a
    host name (``--allowed-host``): a listed name is one other machines use. A
    token does not tell the two apart: ``nova serve`` always requires one.
    """
    return not loopback_bind or listed_hosts or oidc_configured()


def _defaults_apply(shared: bool, headers: Mapping[str, str]) -> bool:
    """A proxied request's caller is not provably on this machine."""
    return shared or any(header in headers for header in PROXY_HEADERS)


def max_diff_concurrency(explicit: int | None = None, *, shared: bool = True) -> int | None:
    """The comparisons at once: *explicit* (``--max-diff-concurrency``), else the environment."""
    return _limit(explicit, ENV_MAX_DIFF_CONCURRENCY, DEFAULT_MAX_DIFF_CONCURRENCY, shared)


def concurrency_bound(
    configured: int | None, *, shared: bool, headers: Mapping[str, str]
) -> int | None:
    """How many comparisons may be in progress when one more is asked for."""
    if configured is None and _defaults_apply(shared, headers):
        return DEFAULT_MAX_DIFF_CONCURRENCY
    return configured


def _diff_command(
    run_a: str, run_b: str, replays: Mapping[str, str | None] | None
) -> tuple[str, str]:
    """The ``nova diff`` command for two runs, and what to add to the message about it.

    ``nova diff`` finds a captured run by its id, and a replay by its path only.
    *replays* gives the path of each side that is a replay, or ``None`` for a caller
    who is not shown server paths.
    """
    refs: list[Word] = []
    hidden = []
    for run in (run_a, run_b):
        path = (replays or {}).get(run, run)
        if path is None:
            hidden.append(run)
            refs.append(gap(f"path of {run}"))
        else:
            refs.append(path if path == run else Path(path))
    note = ""
    if hidden:
        note = (
            " A replay is given by its path: on the server, the directory named by its id "
            "in `replays` under NOVAFABRIC_HOME (default `~/.novafabric`)."
        )
    return nova_command("nova diff", *refs), note


def busy_detail(
    limit: int, run_a: str, run_b: str, replays: Mapping[str, str | None] | None = None
) -> str:
    """What the 503 says: which limit, how to set it, and what still works."""
    command, note = _diff_command(run_a, run_b, replays)
    return (
        f"Not compared: the API limit of {limit:,} comparisons at a time is reached "
        f"(nova serve --max-diff-concurrency, or {ENV_MAX_DIFF_CONCURRENCY}). Try again "
        f"in a few seconds. `{command}` compares them without this limit.{note}"
    )


def read_bounds(
    configured: Configured, *, shared: bool, headers: Mapping[str, str]
) -> tuple[int, int, int, int, int] | None:
    """The bounds of one request, as ``ReadLimits`` takes them; ``None`` for none.

    *configured* is what was set explicitly. A request carrying a proxy header gets
    the defaults too: its caller is not provably on this machine.
    """
    bounds = configured
    if _defaults_apply(shared, headers):
        defaults = (
            DEFAULT_MAX_DIFF_CALLS, DEFAULT_MAX_DIFF_BYTES, DEFAULT_MAX_DIFF_VALUES,
            DEFAULT_MAX_DIFF_DEPTH, DEFAULT_MAX_DIFF_MANIFEST_BYTES,
        )
        calls, size, values, depth, manifest = (
            default if value is None else value
            for value, default in zip(configured, defaults, strict=True)
        )
        return calls, size, values, depth, manifest
    if all(bound is None for bound in bounds):
        return None
    calls, size, values, depth, manifest = (
        sys.maxsize if bound is None else bound for bound in bounds
    )
    return calls, size, values, depth, manifest


def _what_is_over(
    measure: str, found: int | None, limit: int, file: str | None
) -> tuple[str, str, tuple[str, str]]:
    """For one run read whole: what is over, the limit's unit and its two settings."""
    size = f"{found:,}" if found is not None else f"more than {limit:,}"
    if measure == "bytes":
        return f"the record files of this run hold {size} bytes", "bytes", (
            "--max-diff-bytes", ENV_MAX_DIFF_BYTES)
    if measure == "values":
        return "the files of this run hold too many values to parse", "values", (
            "--max-diff-values", ENV_MAX_DIFF_VALUES)
    if measure == "depth":
        return "a value in the files of this run is nested too deeply", "levels", (
            "--max-diff-depth", ENV_MAX_DIFF_DEPTH)
    if measure == "manifest_bytes":
        return f"the {file} of this run is larger than is read here", "bytes", (
            "--max-diff-manifest-bytes", ENV_MAX_DIFF_MANIFEST_BYTES)
    return f"this run holds {size} model-call and tool-call records", "records", (
        "--max-diff-calls", ENV_MAX_DIFF_CALLS)


def whole_run_detail(
    measure: str, limit: int, found: int | None = None, file: str | None = None
) -> str:
    """What a 413 says on a route that loads one run whole and takes no pages."""
    what, unit, (option, env) = _what_is_over(measure, found, limit, file)
    return (
        f"Not done: {what}, above the API limit of {limit:,} {unit} "
        f"(nova serve {option}, or {env}). The `nova` command line has no such limit."
    )


def rocrate_too_large_detail(limit: int, found: int) -> str:
    """What a 413 says when the files an RO-Crate would pack are over the byte limit."""
    return (
        f"Not done: the top-level and seal files an RO-Crate of this run would pack are "
        f"{found:,} bytes, above the API limit of {limit:,} bytes (nova serve --max-diff-bytes, or "
        f"{ENV_MAX_DIFF_BYTES}). The `nova` command line has no such limit."
    )


def audit_bundle_too_large_detail(limit: int, found: int) -> str:
    """What a 413 says when the files an audit bundle would carry are over the byte limit."""
    return (
        f"Not done: the run files this audit bundle would carry are {found:,} bytes, above "
        f"the API limit of {limit:,} bytes (nova serve --max-diff-bytes, or "
        f"{ENV_MAX_DIFF_BYTES}). `nova audit bundle` has no such limit."
    )


def whole_file_detail(measure: str, limit: int, name: str) -> str:
    """What is said of one capsule file that is over a read limit."""
    option, env = {
        "bytes": ("--max-diff-bytes", ENV_MAX_DIFF_BYTES),
        "values": ("--max-diff-values", ENV_MAX_DIFF_VALUES),
        "depth": ("--max-diff-depth", ENV_MAX_DIFF_DEPTH),
        "records": ("--max-diff-calls", ENV_MAX_DIFF_CALLS),
        "manifest_bytes": ("--max-diff-manifest-bytes", ENV_MAX_DIFF_MANIFEST_BYTES),
    }[measure]
    return (
        f"{name} is over the API {measure.replace('_', ' ')} limit of {limit:,} "
        f"(nova serve {option}, or {env}). The `nova` command line has no such limit."
    )


def too_large_detail(
    measure: str,
    limit: int,
    found: int | None,
    run_a: str,
    run_b: str | None = None,
    file: str | None = None,
    paged: bool = False,
    replays: Mapping[str, str | None] | None = None,
) -> str:
    """What a 413 says: which limit, what exceeds it, and what still works.

    Without *run_b* it is the detail of one run (``GET /api/runs/{run_id}``),
    *paged* when that request asked for a page. *replays*: see :func:`_diff_command`.
    """
    runs = "these two runs" if run_b else "this run"
    size = f"{found:,}" if found is not None else f"more than {limit:,}"
    if measure == "run_bytes":
        what = f"the record files of {runs} hold {size} bytes"
        setting = ("--max-diff-bytes", ENV_MAX_DIFF_BYTES)
    elif measure == "bytes":
        files = "model-call and tool-call files" if run_b else "record files"
        what = f"the {files} of {runs} hold {size} bytes"
        if paged:
            what = f"the page asked for, or one record of this run, holds {size} bytes"
        setting = ("--max-diff-bytes", ENV_MAX_DIFF_BYTES)
    elif measure == "values":
        what = f"the files of {runs} hold too many values to parse"
        if paged:
            what = "the page asked for, or one record of this run, holds too many values"
        setting = ("--max-diff-values", ENV_MAX_DIFF_VALUES)
    elif measure == "depth":
        what = f"a value in the files of {runs} is nested too deeply"
        setting = ("--max-diff-depth", ENV_MAX_DIFF_DEPTH)
    elif measure == "manifest_bytes":
        what = f"the {file} of {'one of these runs' if run_b else 'this run'} is larger"
        what += " than is read here"
        setting = ("--max-diff-manifest-bytes", ENV_MAX_DIFF_MANIFEST_BYTES)
    else:
        records = "model-call and tool-call records"
        if paged:
            records = "model-call records"  # all of them are looked at for any page
        what = f"{runs} {'hold' if run_b else 'holds'} {size} {records}"
        setting = ("--max-diff-calls", ENV_MAX_DIFF_CALLS)
    unit = {"manifest_bytes": "bytes", "depth": "levels"}.get(measure, measure)
    command, note = _diff_command(run_a, run_b, replays) if run_b else ("nova diff", "")
    reads = "compares them" if run_b else "reads runs"
    by = f"nova serve {setting[0]}, or {setting[1]}"
    if measure == "run_bytes":
        unit = "bytes for a paged read"
        by = f"{PAGED_READ_FACTOR} times {by}"
    paging = ""
    # A run too large to be read in pages is not told to ask for them.
    pageable = not (measure == "bytes" and found and found > limit * PAGED_READ_FACTOR)
    if run_b is None and pageable and measure in ("bytes", "values", "records"):
        if not paged:
            paging = "It may be answered in pages (`?limit=…&offset=…`). "
        elif measure != "records":
            paging = "Ask for a smaller `limit`. "
    return (
        f"Not {'compared' if run_b else 'shown'}: {what}, above the API limit of "
        f"{limit:,} {unit} ({by}). "
        f"{paging}`{command}` {reads} without a limit.{note}"
    )
