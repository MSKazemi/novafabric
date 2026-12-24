"""The ADR-0339 read limits on ``nova server`` routes that load capsule files whole.

They are the limits and defaults of a shared ``nova serve``, set by the same
``NOVA_SERVE_MAX_DIFF_*`` variables. Over one is a 413 naming the file and the variable.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from novafabric.serve import diff_limits
from novafabric.server.errors import PayloadTooLargeError

#: The most rows one answer of an unpaged list holds; more are cut and said so.
MAX_LIST_ROWS = 10_000

_VARIABLE = {
    "records": diff_limits.ENV_MAX_DIFF_CALLS,
    "bytes": diff_limits.ENV_MAX_DIFF_BYTES,
    "values": diff_limits.ENV_MAX_DIFF_VALUES,
    "depth": diff_limits.ENV_MAX_DIFF_DEPTH,
    "manifest_bytes": diff_limits.ENV_MAX_DIFF_MANIFEST_BYTES,
}


def hold_run(capsule_dir: Path, names: Iterable[str] = ()) -> None:
    """Refuse a run a route loads whole: its records together, then each of *names*.

    Raises:
        PayloadTooLargeError: the run or a file is over a read limit.
    """
    from novafabric.serve.run_detail_read import check_run  # noqa: PLC0415

    _hold(lambda limits: check_run(capsule_dir, limits), "the record files of this run")
    hold_files(capsule_dir, names)


def hold_files(capsule_dir: Path, names: Iterable[str]) -> None:
    """Refuse a capsule file too large for a route that loads it whole.

    Raises:
        PayloadTooLargeError: a file is over a read limit.
    """
    from novafabric.serve.run_detail_read import check_files  # noqa: PLC0415

    _hold(lambda limits: check_files(capsule_dir, limits, names), "a capsule file")


def _hold(check: Callable[..., None], what: str) -> None:
    from novafabric.diff._engine import ComparisonTooLargeError, ReadLimits  # noqa: PLC0415

    bounds = diff_limits.read_bounds((
        diff_limits.max_diff_calls(),
        diff_limits.max_diff_bytes(),
        diff_limits.max_diff_values(),
        diff_limits.max_diff_depth(),
        diff_limits.max_diff_manifest_bytes(),
    ), shared=True, headers={})
    if bounds is None:  # not on a shared server
        return
    try:
        check(ReadLimits(*bounds))
    except ComparisonTooLargeError as exc:
        measure = exc.measure.replace("_", " ")
        raise PayloadTooLargeError(
            f"{exc.file or what} is over the {measure} limit of {exc.limit:,} "
            f"({_VARIABLE.get(exc.measure, diff_limits.ENV_MAX_DIFF_BYTES)}); nothing was done",
            code="capsule_file_too_large",
        ) from exc
