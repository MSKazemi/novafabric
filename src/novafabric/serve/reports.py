"""Report query functions for /api/reports/* endpoints.

Each function returns (columns: list[str], rows: list[dict]).
Rows are plain dicts with str/int/float/bool/None values — safe for CSV and JSON.
"""
from __future__ import annotations

import csv
import io
import json
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from novafabric._capture_gaps import (
    CAPTURE_GAPS_FIELD,
    call_gap_text,
    capsule_capture_gaps,
    mark_capture_gaps,
)
from novafabric._counts import MISSING_COUNTS_FIELD, stored_count
from novafabric._numbers import finite_number
from novafabric._safe_path import is_safe_path_segment
from novafabric._sqlite_util import read_database
from novafabric._time_bounds import lower_bound, upper_bound
from novafabric._utf8 import encodable
from novafabric.capsule._manifest_write import sealed_capsule_containing
from novafabric.serve import capsule_access
from novafabric.serve.aggregates import AggregateCondition, AggregateVerdict, refuse
from novafabric.serve.audit import TailBudget
from novafabric.serve.capsule_loader import (
    TooManyCapsulesError,
    Truncation,
    discover_capsule_dirs,
    fallback_truncation,
    list_run_summaries,
    list_run_summaries_bounded,
)
from novafabric.serve.seal_listing import SEAL_INVALID_FIELD, SealListing
from novafabric.server.usage_export import safe_cell

if TYPE_CHECKING:
    from novafabric.serve.evidence_verify import BundleVerdictCache

# ── helpers ──────────────────────────────────────────────────────────────────


# Row-level report responses are bounded (ADR-0199 rule 1): aggregate reports
# push their reduction into SQL; the one row-level report (run history) caps at
# this many rows per response until the cursor-paged route envelope lands.
MAX_REPORT_ROWS = 10_000

#: Newest rows the evaluation, policy and seal reports list.
MAX_LISTED_ROWS = 500

#: Columns of a summed report whose runs may lack call records.
GAP_RUNS_COLUMN = "runs_with_capture_gaps"
GAP_UNCHECKED_COLUMN = "capture_gaps_unchecked_runs"

#: Answer headers of a CSV that is cut. A note line in the file would read as a row.
CSV_TRUNCATED_HEADER = "X-Nova-Report-Truncated"
CSV_ROWS_HEADER = "X-Nova-Report-Rows"


def csv_headers(name: str, rows: int, *, cut: bool) -> dict[str, str]:
    """For ``<name>.csv``; when *cut*, for ``<name>-partial.csv`` with the headers that say so."""
    filename = f"{name}-partial.csv" if cut else f"{name}.csv"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if cut:
        headers |= {CSV_TRUNCATED_HEADER: "true", CSV_ROWS_HEADER: str(rows)}
    return headers


def cut_note(most: int) -> str:
    """What a list that holds only its newest *most* rows says."""
    return (
        f"Only the newest {most:,} rows are listed; more match. "
        "Narrow the filters to see the rest."
    )


def cut_rows(
    rows: list[dict[str, Any]], most: int | None
) -> tuple[list[dict[str, Any]], list[str]]:
    """The first *most* of *rows*, and the note that says so when there were more."""
    if most is None or len(rows) <= most:
        return rows, []
    return rows[:most], [cut_note(most)]


class ReportTooLargeError(HTTPException):
    """413: the report is about a whole that is over the row limit, so no part is given."""

    def __init__(self, detail: str) -> None:
        super().__init__(status_code=413, detail=detail)


def _read_rows(db_path: Path, sql: str, params: list[Any]) -> list[Any]:
    """Rows of a report query, as mappings; writes nothing inside a sealed capsule."""
    import sqlite3

    def query(con: sqlite3.Connection) -> list[Any]:
        con.row_factory = sqlite3.Row
        return con.execute(sql, params).fetchall()

    return read_database(db_path, query)


class ReportNotFoundError(HTTPException):
    """404: what the report was asked about is not recorded.

    A table of blanks would read as a result ("nothing changed", "no regression").
    """

    def __init__(self, detail: str) -> None:
        super().__init__(status_code=404, detail=detail)


def _nothing_recorded(exc: Exception) -> None:
    """Return when *exc* says the schema holds no such records; else raise 503.

    A report emptied by a corrupt or locked database would read as "no failures".
    """
    import sqlite3

    if isinstance(exc, sqlite3.OperationalError) and str(exc).startswith(
        ("no such table", "no such column")
    ):
        return
    raise ReportSourceUnreadableError("registry database", exc) from exc


def _cache_conn(db_path: Path) -> Any | None:
    """Open the runs_cache index, or ``None`` to signal filesystem fallback.

    Returns ``None`` when the cache table is empty or unavailable — never a
    live connection over an empty cache, so an unpopulated index does not
    masquerade as "zero runs". Caller must close the returned connection.
    """
    import sqlite3

    from novafabric.registry.runs_cache import (
        ensure_runs_cache,
        has_cached_runs,
        widen_page_cache,
    )

    if sealed_capsule_containing(db_path) is not None:
        return None  # building the cache writes: the caller reads the capsules instead
    try:
        con = sqlite3.connect(str(db_path))
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA secure_delete=ON")  # zero what is deleted
        widen_page_cache(con)
        ensure_runs_cache(con)
        if not has_cached_runs(con):
            con.close()
            return None
        return con
    except Exception:  # noqa: BLE001
        return None


def _summaries_from_cache(
    db_path: Path,
    from_ts: str | None,
    to_ts: str | None,
    status: str | None = None,
    agent: str | None = None,
    limit: int = MAX_REPORT_ROWS,
) -> list[dict[str, Any]] | None:
    """Return run summaries from the runs_cache index, or ``None`` to fall back.

    The cache stores exactly the columns ``list_run_summaries`` produces, so the
    returned dicts are field-compatible with the disk-scan path.  Date, status and
    agent filters are applied at the SQL layer via ``query_runs``.  Bounded to
    ``limit`` newest rows (ADR-0199) — aggregate reports must not use this
    helper; they call the SQL aggregate functions in ``runs_cache`` instead.
    """
    from novafabric.registry.runs_cache import query_runs_page

    con = _cache_conn(db_path)
    if con is None:
        return None
    try:
        return query_runs_page(
            con,
            limit=limit,
            since=from_ts,
            until=to_ts,
            status=status,
            agent=agent,
        )
    except Exception:  # noqa: BLE001
        return None
    finally:
        con.close()


def _succeeded(run: dict[str, Any]) -> bool:
    """The same rule as the runs index: a run that did not finish is not a success."""
    if run.get("status") in ("failure", "partial", "aborted"):
        return False
    return run.get("exit_code") == 0 or run.get("status") == "ok"


def _summaries_to_total(capsule_dir: Path) -> list[dict[str, Any]]:
    """Every run summary, for a total made without the runs index.

    Raises:
        TooManyCapsulesError: more capsules than one request reads. None is read,
            since a total over some of them is not the total.
    """
    cut = fallback_truncation(discover_capsule_dirs(capsule_dir))
    if cut is not None:
        raise TooManyCapsulesError(cut.on_disk, cut.read)
    return list_run_summaries(capsule_dir)


def cut_off_refusal(exc: TooManyCapsulesError) -> AggregateVerdict:
    """The ADR-0234 refusal for a report that would total part of the store."""
    return refuse(
        AggregateCondition.TRUNCATED_SOURCE,
        reason=(
            f"there is no runs index, and the {exc.capsules} capsules on disk are "
            f"more than the {exc.limit} read without one, so no total was computed"
        ),
        remedy=Truncation(read=exc.limit, on_disk=exc.capsules).as_dict()["remedy"],
        on_disk=exc.capsules,
    )


def run_history_truncation(capsule_dir: Path, db_path: Path | None) -> Truncation | None:
    """What run history leaves out: nothing when the runs index answers it."""
    con = _cache_conn(db_path) if db_path is not None else None
    if con is not None:
        con.close()
        return None
    return fallback_truncation(discover_capsule_dirs(capsule_dir))


def _ts_str(value: Any) -> str:
    """Normalise a timestamp value (str or datetime) to an ISO 8601 string."""
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)


def _filter_by_date(
    rows: list[dict[str, Any]],
    from_ts: str | None,
    to_ts: str | None,
    ts_field: str = "created_at",
) -> list[dict[str, Any]]:
    if from_ts:
        since = lower_bound(from_ts)
        rows = [r for r in rows if _ts_str(r.get(ts_field)) >= since]
    if to_ts:
        until = upper_bound(to_ts)
        # A row with no date is not known to be inside the bound.
        rows = [r for r in rows if "" < _ts_str(r.get(ts_field)) <= until]
    return rows


def rows_to_csv(columns: list[str], rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore", lineterminator="\r\n")
    w.writeheader()
    # Agent, tool and model names come from capsules: a text cell must not run as
    # a spreadsheet formula.
    w.writerows(
        {k: safe_cell(v) if isinstance(v, str) else v for k, v in row.items()} for row in rows
    )
    return buf.getvalue()


# ── 1. Run History ────────────────────────────────────────────────────────────

RUN_HISTORY_COLS = [
    "run_id", "created_at", "finished_at", "status",
    "duration_ms", "exit_code", "model_call_count", "tool_call_count",
]

def _run_history_raw(
    capsule_dir: Path,
    from_ts: str | None = None,
    to_ts: str | None = None,
    status: str | None = None,
    agent: str | None = None,
    db_path: Path | None = None,
    limit: int = MAX_REPORT_ROWS,
) -> list[dict[str, Any]]:
    cached = (
        _summaries_from_cache(db_path, from_ts, to_ts, status, agent, limit)
        if db_path is not None
        else None
    )
    if cached is not None:
        return cached  # filtered in SQL, before the limit
    rows, _cut = list_run_summaries_bounded(capsule_dir)
    rows = _filter_by_date(rows, from_ts, to_ts)
    if status and status != "all":
        rows = [r for r in rows if r.get("status") == status]
    if agent:
        rows = [
            r for r in rows
            if agent.lower() in " ".join(r.get("command") or []).lower()
        ]
    return rows


def report_run_history(
    capsule_dir: Path,
    from_ts: str | None = None,
    to_ts: str | None = None,
    status: str | None = None,
    agent: str | None = None,
    db_path: Path | None = None,
    seals: SealListing | None = None,
    limit: int = MAX_REPORT_ROWS,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Run history; the newest *limit* matching runs when the runs index answers."""
    raw = _run_history_raw(capsule_dir, from_ts, to_ts, status, agent, db_path, limit)
    return _run_history_table(raw, seals)


def _run_history_table(
    raw: list[dict[str, Any]], seals: SealListing | None
) -> tuple[list[str], list[dict[str, Any]]]:
    """Columns and rows; a run whose seal does not verify gains ``seal_invalid``."""
    probes = [{"capsule_path": r.get("capsule_path")} for r in raw]
    (seals or SealListing()).flag(probes)
    gap_probes = mark_capture_gaps([dict(r) for r in raw])
    rows = _run_history_project(raw)
    for row, probe, gap_probe in zip(rows, probes, gap_probes, strict=True):
        if text := call_gap_text(gap_probe.get(CAPTURE_GAPS_FIELD) or {}):
            row[CAPTURE_GAPS_FIELD] = text
        if probe.get(SEAL_INVALID_FIELD):
            row[SEAL_INVALID_FIELD] = True
    # Only the columns some row needs; the newer one is last.
    extra = [c for c in (SEAL_INVALID_FIELD, CAPTURE_GAPS_FIELD) if any(c in r for r in rows)]
    return [*RUN_HISTORY_COLS, *extra] if extra else RUN_HISTORY_COLS, rows


def _run_history_project(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        row: dict[str, Any] = {}
        for c in RUN_HISTORY_COLS:
            v = r.get(c)
            row[c] = _ts_str(v) if c in ("created_at", "finished_at") else v
        out.append(row)
    return out


def report_run_history_page(
    capsule_dir: Path,
    from_ts: str | None = None,
    to_ts: str | None = None,
    status: str | None = None,
    agent: str | None = None,
    db_path: Path | None = None,
    limit: int = 1000,
    after: tuple[str | None, str] | None = None,
    seals: SealListing | None = None,
    *,
    with_total: bool = True,
) -> tuple[list[str], list[dict[str, Any]], tuple[str | None, str] | None, int | None]:
    """Keyset-paged run history (ADR-0199 rule 2).

    Returns ``(columns, rows, next_after, total)``. ``next_after`` is the
    ``(created_at, run_id)`` position of the last returned row when a further
    page may exist, else ``None``. ``with_total=False`` leaves the total ``None``
    and saves the count, which reads every match again. Falls back to the (bounded) filesystem path
    when the cache is unavailable: offset-free, one page, so ``next_after`` is
    ``None`` there even when ``total``, of the runs read, is larger than the page.
    """
    con = _cache_conn(db_path) if db_path is not None else None
    if con is None:
        found = _run_history_raw(capsule_dir, from_ts, to_ts, status, agent)
        cols, rows = _run_history_table(found[:limit], seals)
        return cols, rows, None, len(found)
    try:
        from novafabric.registry.runs_cache import query_runs, query_runs_page

        total: int | None = None
        if with_total:
            raw, total = query_runs(
                con, limit=limit, since=from_ts, until=to_ts, status=status, agent=agent,
                after=after,
            )
        else:
            raw = query_runs_page(
                con, limit=limit, since=from_ts, until=to_ts, status=status, agent=agent,
                after=after,
            )
    finally:
        con.close()
    cols, rows = _run_history_table(raw, seals)
    next_after: tuple[str | None, str] | None = None
    if len(raw) == limit and raw:
        last = raw[-1]
        # None stays None: the index reads "" as a time before every other, so
        # the undated runs already returned would be returned again.
        created_at = last.get("created_at")
        next_after = (
            None if created_at is None else str(created_at),
            str(last.get("run_id") or ""),
        )
    return cols, rows, next_after, total


class RunHistoryPagingError(RuntimeError):
    """A page of the run-history export did not move past the page before it."""


def _keyset_order(position: tuple[str | None, str]) -> tuple[bool, str, str]:
    """A keyset position as the index orders it; a page moves to a smaller one."""
    created_at, run_id = position
    return created_at is not None, created_at or "", run_id


def check_run_history(
    from_ts: str | None, to_ts: str | None, status: str | None, agent: str | None, db_path: Path
) -> None:
    """Raise ``StoredRecordError`` before :func:`iter_run_history_csv` starts, not within it.

    A response that has started keeps its 200, so an error on a later page could only cut the
    download off.
    """
    con = _cache_conn(db_path)
    if con is None:
        return
    try:
        from novafabric.registry.runs_cache import check_rows  # noqa: PLC0415

        check_rows(con, since=from_ts, until=to_ts, status=status, agent=agent)
    finally:
        con.close()


def iter_run_history_csv(
    capsule_dir: Path,
    from_ts: str | None = None,
    to_ts: str | None = None,
    status: str | None = None,
    agent: str | None = None,
    db_path: Path | None = None,
    page_size: int = 1000,
    seals: SealListing | None = None,
) -> Any:
    """Yield the run-history CSV in keyset pages — bounded memory at any size."""
    header_written = False
    after: tuple[str | None, str] | None = None
    # The header goes out before later pages are verified, so a stream always
    # carries the seal column.
    columns = [*RUN_HISTORY_COLS, SEAL_INVALID_FIELD, CAPTURE_GAPS_FIELD]
    seals = seals or SealListing()
    con = _cache_conn(db_path) if db_path is not None else None
    if con is None:
        # Without the index there is no keyset to page by: one bounded read.
        _cols, rows = report_run_history(
            capsule_dir, from_ts, to_ts, status, agent, seals=seals
        )
        yield rows_to_csv(columns, rows)
        return
    con.close()
    while True:
        previous = after
        _cols, rows, after, _total = report_run_history_page(
            capsule_dir,
            from_ts,
            to_ts,
            status,
            agent,
            db_path=db_path,
            limit=page_size,
            after=after,
            seals=seals,
            with_total=False,
        )
        if previous and after and _keyset_order(after) >= _keyset_order(previous):
            # Raise, so the download fails: going on could stream for ever, and
            # ending here would pass a cut file off as the whole history.
            raise RunHistoryPagingError(
                "run-history export stopped: the next page did not move past the last one"
            )
        chunk = rows_to_csv(columns, rows)
        if header_written:
            # rows_to_csv repeats the header; strip it on later pages.
            chunk = chunk.split("\r\n", 1)[1] if "\r\n" in chunk else ""
        if chunk:
            yield chunk
        header_written = True
        if after is None:
            return


def _state_seals(
    columns: list[str],
    rows: list[dict[str, Any]],
    members: Iterable[tuple[object, object]],
    seals: SealListing | None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Say in each summed row how many of its runs have a bad or unchecked seal.

    *members* holds ``(capsule_path, key)`` per summed run, newest first; the key
    is the run's value of ``columns[0]``. The runs stay in the totals, and a
    column is added only when its count is not zero.
    """
    key_of = {path: key for path, key in members if isinstance(path, str) and path}
    invalid, unchecked = (seals or SealListing()).check_among(key_of)
    stated = list(columns)
    for column, paths in (("seal_invalid_runs", invalid), ("seal_unchecked_runs", unchecked)):
        if paths:
            counts = Counter(key_of[path] for path in paths)
            for row in rows:
                row[column] = counts[row[columns[0]]]
            stated.append(column)
    return stated, rows


def _lacks_a_count(run: dict[str, Any]) -> bool:
    """Whether a run summary holds no usable model or tool call count."""
    return run.get("model_call_count") is None or run.get("tool_call_count") is None


def _state_missing_counts(
    columns: list[str], rows: list[dict[str, Any]]
) -> tuple[list[str], list[dict[str, Any]]]:
    """Say in each summed row how many of its runs have a count left out of it.

    As :func:`_state_seals` does, the column is added only when a count is not zero.
    """
    if any(row.get(MISSING_COUNTS_FIELD) for row in rows):
        return [*columns, MISSING_COUNTS_FIELD], rows
    for row in rows:
        row.pop(MISSING_COUNTS_FIELD, None)
    return columns, rows


def _call_gap_paths(paths: Iterable[object]) -> tuple[set[str], list[str]]:
    """The paths whose capsule says calls may be missing, and those not checked.

    At most :data:`MAX_REPORT_ROWS` capsules are read; pass the newest first. The
    rest, and any whose manifest could not be read, are not checked.
    """
    named = [path for path in paths if isinstance(path, str) and path]
    gapped: set[str] = set()
    unchecked = named[MAX_REPORT_ROWS:]
    for path in named[:MAX_REPORT_ROWS]:
        gaps = capsule_capture_gaps(Path(path))
        if gaps is None:
            unchecked.append(path)
        elif call_gap_text(gaps):
            gapped.add(path)
    return gapped, unchecked


def _state_gaps(
    columns: list[str],
    rows: list[dict[str, Any]],
    members: Iterable[tuple[object, object]],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Say in each summed row how many of its runs may lack call records.

    *members* as for :func:`_state_seals`. Columns are added only when not zero.
    """
    key_of = {path: key for path, key in members if isinstance(path, str) and path}
    gapped, unread = _call_gap_paths(key_of)
    stated = list(columns)
    if gapped:
        counts = Counter(key_of[path] for path in gapped)
        for row in rows:
            row[GAP_RUNS_COLUMN] = counts[row[columns[0]]]
        stated.append(GAP_RUNS_COLUMN)
    if unread:
        unchecked = Counter(key_of[path] for path in unread)
        for row in rows:
            row[GAP_UNCHECKED_COLUMN] = unchecked[row[columns[0]]]
        stated.append(GAP_UNCHECKED_COLUMN)
    return stated, rows


def _newest_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: _ts_str(r.get("created_at")), reverse=True)


def _agent_of(row: dict[str, Any]) -> str:
    cmd = row.get("command") or []
    return str(cmd[0]) if cmd else "(unknown)"


# ── 2. Cost Burn ──────────────────────────────────────────────────────────────

COST_BURN_COLS = ["agent", "runs", "model_calls", "tool_calls"]

def report_cost_burn(
    capsule_dir: Path,
    from_ts: str | None = None,
    to_ts: str | None = None,
    db_path: Path | None = None,
    seals: SealListing | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    if db_path is not None:
        con = _cache_conn(db_path)
        if con is not None:
            from novafabric.registry.runs_cache import (
                aggregate_runs_by_agent,
                capsule_groups_in_window,
            )

            try:
                out = aggregate_runs_by_agent(con, since=from_ts, until=to_ts)
                groups = capsule_groups_in_window(con, since=from_ts, until=to_ts)
                members = [(path, agent) for path, agent, _ in groups]
                columns, out = _state_gaps(*_state_missing_counts(COST_BURN_COLS, out), members)
                return _state_seals(columns, out, members, seals)
            except Exception:  # noqa: BLE001
                pass  # fall through to the filesystem scan
            finally:
                con.close()
    rows = _summaries_to_total(capsule_dir)
    rows = _filter_by_date(rows, from_ts, to_ts)
    buckets: dict[str, dict[str, Any]] = {}
    for r in rows:
        key = _agent_of(r)
        b = buckets.setdefault(
            key,
            {"agent": key, "runs": 0, "model_calls": 0, "tool_calls": 0, MISSING_COUNTS_FIELD: 0},
        )
        b["runs"] += 1
        b["model_calls"] += r.get("model_call_count") or 0
        b["tool_calls"] += r.get("tool_call_count") or 0
        b[MISSING_COUNTS_FIELD] += _lacks_a_count(r)
    out = sorted(buckets.values(), key=lambda x: x["runs"], reverse=True)
    scanned = [(r.get("capsule_path"), _agent_of(r)) for r in _newest_first(rows)]
    columns, out = _state_gaps(*_state_missing_counts(COST_BURN_COLS, out), scanned)
    return _state_seals(columns, out, scanned, seals)


# ── 3. Throughput ─────────────────────────────────────────────────────────────

THROUGHPUT_COLS = ["window", "runs", "successes", "failures", "success_rate_pct"]

def report_throughput(
    capsule_dir: Path,
    from_ts: str | None = None,
    to_ts: str | None = None,
    resolution: str = "1d",
    db_path: Path | None = None,
    seals: SealListing | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    prefix_len = {"1h": 13, "1d": 10, "1w": 7}.get(resolution, 10)
    if db_path is not None:
        con = _cache_conn(db_path)
        if con is not None:
            from novafabric.registry.runs_cache import (
                aggregate_runs_windowed,
                capsule_groups_in_window,
            )

            try:
                windows = aggregate_runs_windowed(
                    con, prefix_len=prefix_len, since=from_ts, until=to_ts
                )
                out = []
                for b in windows:
                    rate = (
                        round(b["successes"] / b["runs"] * 100, 1) if b["runs"] else 0.0
                    )
                    out.append({**b, "success_rate_pct": rate})
                groups = capsule_groups_in_window(con, since=from_ts, until=to_ts)
                members = [(path, ts[:prefix_len]) for path, _, ts in groups]
                return _state_seals(THROUGHPUT_COLS, out, members, seals)
            except Exception:  # noqa: BLE001
                pass  # fall through to the filesystem scan
            finally:
                con.close()
    rows = _summaries_to_total(capsule_dir)
    rows = _filter_by_date(rows, from_ts, to_ts)
    buckets: dict[str, dict[str, Any]] = {}
    for r in rows:
        ts = _ts_str(r.get("created_at"))[:prefix_len]
        if not ts:
            continue
        b = buckets.setdefault(ts, {"window": ts, "runs": 0, "successes": 0, "failures": 0})
        b["runs"] += 1
        if _succeeded(r):
            b["successes"] += 1
        else:
            b["failures"] += 1
    out = []
    for b in sorted(buckets.values(), key=lambda x: x["window"]):
        rate = round(b["successes"] / b["runs"] * 100, 1) if b["runs"] else 0.0
        out.append({**b, "success_rate_pct": rate})
    scanned = [
        (r.get("capsule_path"), window)
        for r in _newest_first(rows)
        if (window := _ts_str(r.get("created_at"))[:prefix_len])
    ]
    return _state_seals(THROUGHPUT_COLS, out, scanned, seals)


# ── 4. Executive Summary ──────────────────────────────────────────────────────

EXECUTIVE_COLS = [
    "period", "total_runs", "successes", "failures",
    "success_rate_pct", "total_model_calls", "total_tool_calls",
]

def report_executive_summary(
    capsule_dir: Path,
    from_ts: str | None = None,
    to_ts: str | None = None,
    db_path: Path | None = None,
    seals: SealListing | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    totals: dict[str, int] | None = None
    paths: list[Any] = []
    if db_path is not None:
        con = _cache_conn(db_path)
        if con is not None:
            from novafabric.registry.runs_cache import capsule_paths_in_window, runs_totals

            try:
                totals = runs_totals(con, since=from_ts, until=to_ts)
                paths = list(capsule_paths_in_window(con, since=from_ts, until=to_ts))
            except Exception:  # noqa: BLE001
                totals = None
            finally:
                con.close()
    if totals is None:
        rows = _summaries_to_total(capsule_dir)
        rows = _filter_by_date(rows, from_ts, to_ts)
        total = len(rows)
        newest = sorted(rows, key=lambda r: _ts_str(r.get("created_at")), reverse=True)
        paths = [r.get("capsule_path") for r in newest]
        successes = sum(1 for r in rows if _succeeded(r))
        totals = {
            "total_runs": total,
            "successes": successes,
            "failures": total - successes,
            "model_calls": sum(r.get("model_call_count") or 0 for r in rows),
            "tool_calls": sum(r.get("tool_call_count") or 0 for r in rows),
            MISSING_COUNTS_FIELD: sum(map(_lacks_a_count, rows)),
        }
    period = f"{from_ts or 'all'} – {to_ts or 'now'}"
    # ADR-0234 D2: a success rate over zero runs has no denominator. It is
    # undefined (null), not 0% — "0% success" would read as "everything failed".
    rate: float | None = (
        round(totals["successes"] / totals["total_runs"] * 100, 1)
        if totals["total_runs"]
        else None
    )
    out: list[dict[str, Any]] = [{
        "period": period,
        "total_runs": totals["total_runs"],
        "successes": totals["successes"],
        "failures": totals["failures"],
        "success_rate_pct": rate,
        "total_model_calls": totals["model_calls"],
        "total_tool_calls": totals["tool_calls"],
    }]
    columns = list(EXECUTIVE_COLS)
    if missing := totals.get(MISSING_COUNTS_FIELD):
        out[0][MISSING_COUNTS_FIELD] = missing
        columns.append(MISSING_COUNTS_FIELD)
    gapped, unread = _call_gap_paths(paths)
    for column, value in ((GAP_RUNS_COLUMN, len(gapped)), (GAP_UNCHECKED_COLUMN, len(unread))):
        if value:
            out[0][column] = value
            columns.append(column)
    # The runs stay in the totals; the row says how many of them have a bad seal.
    counts = (seals or SealListing()).count(paths)
    for column, value in (
        ("seal_invalid_runs", counts.invalid),
        ("seal_unchecked_runs", counts.unchecked),
    ):
        if value:
            out[0][column] = value
            columns.append(column)
    return columns, out


# ── 5. Evidence Inventory ─────────────────────────────────────────────────────

EVIDENCE_COLS = ["bundle_id", "run_id", "created_at", "size_bytes", "verified", "signer_trust"]

def report_evidence_inventory(
    from_ts: str | None = None,
    to_ts: str | None = None,
    *,
    verdicts: BundleVerdictCache | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """One row per Evidence Bundle, with the verdict ``GET /api/evidence`` gives it.

    Same reader as the list route: regular files only (a planted link is not
    listed), the operator's signer trust list (``NOVAFABRIC_EVIDENCE_TRUSTED_KEYS``)
    and the TSA chain check. This report used to run the verifier with no anchors,
    so a bundle signed outside the trust list read ``verified: True`` here and
    ``False`` in the list. ``signer_trust`` says whether a trusted key was checked.

    The newest ``MAX_REPORT_ROWS`` bundles are opened, before the dates filter them:
    :func:`evidence_inventory_notes` says when older ones were left out.
    """
    from novafabric.serve.app import _list_evidence_bundles  # noqa: PLC0415

    listed, _total = _list_evidence_bundles(
        limit=MAX_REPORT_ROWS, verdicts=verdicts
    )
    out = [
        {
            "bundle_id": item["bundle_id"],
            "run_id": item["run_id"],
            "created_at": item["timestamp"] or None,
            "size_bytes": item["size_bytes"],
            "verified": item["verified"],
            "signer_trust": item["signer_trust"],
        }
        for item in listed
    ]
    out = _filter_by_date(out, from_ts, to_ts)
    return EVIDENCE_COLS, out


def evidence_inventory_notes() -> list[str]:
    """What the evidence inventory leaves out: bundles past the newest it opens."""
    from novafabric import _paths  # noqa: PLC0415

    folder = _paths.evidence_dir()
    stored = sum(1 for _ in folder.glob("*.zip")) if folder.is_dir() else 0
    if stored <= MAX_REPORT_ROWS:
        return []
    return [
        f"Only the newest {MAX_REPORT_ROWS:,} of {stored:,} stored bundles were read; "
        "older ones are not in this report, whatever its dates."
    ]


# ── 6–10: DB-backed reports (degrade gracefully when table absent) ─────────────

EVAL_REGRESSION_COLS = ["suite_name", "run_at", "passed", "score"]

def report_eval_regression(
    db_path: Path | None,
    from_ts: str | None = None,
    to_ts: str | None = None,
    suite: str | None = None,
    limit: int = MAX_LISTED_ROWS,
) -> tuple[list[str], list[dict[str, Any]]]:
    if not db_path or not db_path.exists():
        return EVAL_REGRESSION_COLS, []
    try:
        sql = "SELECT suite_name, passed, score_json, run_at FROM eval_results WHERE 1=1"
        params: list[Any] = []
        if from_ts:
            sql += " AND run_at >= ?"
            params.append(lower_bound(from_ts))
        if to_ts:
            sql += " AND run_at <= ?"
            params.append(upper_bound(to_ts))
        if suite:
            sql += " AND suite_name = ?"
            params.append(suite)
        sql += " ORDER BY run_at DESC, rowid DESC LIMIT ?"
        rows = _read_rows(db_path, sql, [*params, limit])
        import json as _json
        out = []
        for r in rows:
            score_raw = r["score_json"]
            try:
                # A NaN or infinity could not be written as JSON, so the whole report failed.
                score = finite_number(_json.loads(score_raw).get("score")) if score_raw else None
            except Exception:  # noqa: BLE001
                score = None
            out.append({
                "suite_name": r["suite_name"],
                "run_at": r["run_at"],
                "passed": bool(r["passed"]),
                "score": score,
            })
        return EVAL_REGRESSION_COLS, out
    except Exception as exc:  # noqa: BLE001 — only an absent table is empty
        _nothing_recorded(exc)
        return EVAL_REGRESSION_COLS, []


POLICY_AUDIT_COLS = ["policy_id", "run_id", "result", "message", "checked_at"]

def report_policy_audit(
    db_path: Path | None,
    from_ts: str | None = None,
    to_ts: str | None = None,
    policy_id: str | None = None,
    result: str | None = None,
    limit: int = MAX_LISTED_ROWS,
) -> tuple[list[str], list[dict[str, Any]]]:
    if not db_path or not db_path.exists():
        return POLICY_AUDIT_COLS, []
    try:
        sql = "SELECT policy_id, run_id, result, message, checked_at FROM policy_checks WHERE 1=1"
        params: list[Any] = []
        if from_ts:
            sql += " AND checked_at >= ?"
            params.append(lower_bound(from_ts))
        if to_ts:
            sql += " AND checked_at <= ?"
            params.append(upper_bound(to_ts))
        if policy_id:
            sql += " AND policy_id = ?"
            params.append(policy_id)
        if result:
            sql += " AND result = ?"
            params.append(result)
        sql += " ORDER BY checked_at DESC LIMIT ?"
        rows = _read_rows(db_path, sql, [*params, limit])
        return POLICY_AUDIT_COLS, [dict(r) for r in rows]
    except Exception as exc:  # noqa: BLE001 — only an absent table is empty
        _nothing_recorded(exc)
        return POLICY_AUDIT_COLS, []


SEAL_VERIFICATION_COLS = ["capsule_id", "proposer", "status", "proposed_at"]

def report_seal_verification(
    db_path: Path | None,
    from_ts: str | None = None,
    to_ts: str | None = None,
    limit: int = MAX_LISTED_ROWS,
) -> tuple[list[str], list[dict[str, Any]]]:
    if not db_path or not db_path.exists():
        return SEAL_VERIFICATION_COLS, []
    try:
        sql = "SELECT capsule_id, proposer, status, proposed_at FROM seal_proposals WHERE 1=1"
        params: list[Any] = []
        if from_ts:
            sql += " AND proposed_at >= ?"
            params.append(lower_bound(from_ts))
        if to_ts:
            sql += " AND proposed_at <= ?"
            params.append(upper_bound(to_ts))
        sql += " ORDER BY proposed_at DESC LIMIT ?"
        rows = _read_rows(db_path, sql, [*params, limit])
        return SEAL_VERIFICATION_COLS, [dict(r) for r in rows]
    except Exception as exc:  # noqa: BLE001 — only an absent table is empty
        _nothing_recorded(exc)
        return SEAL_VERIFICATION_COLS, []


CAPSULE_COMPARE_COLS = ["field", "value_a", "value_b", "changed"]
CAPSULE_COMPARE_FIELDS = [
    "status", "duration_ms", "exit_code", "model_call_count",
    "tool_call_count", "novafabric_version",
]
#: What a compared count reads as when the manifest holds something else there.
NOT_A_COUNT = "(not a count)"


def _compared_count(value: Any) -> int | str | None:
    """A manifest count as a comparison answers it; ``inf`` or a list cannot be answered."""
    if value is None:
        return None
    count = stored_count(value)
    return NOT_A_COUNT if count is None else count

def report_capsule_compare(
    capsule_dir: Path,
    run_a: str,
    run_b: str,
    seals: SealListing | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    from novafabric.serve.capsule_loader import (
        ManifestTooLargeError,
        _read_manifest_for_index,
        discover_capsule_dirs,
        load_capsule_manifest,
    )

    def _find(run_id: str) -> tuple[Path | None, dict[str, Any]]:
        for d in discover_capsule_dirs(capsule_dir):
            if d.name == run_id or d.name.startswith(run_id):
                d = capsule_access.hold_capsule(d)
                try:
                    return d, load_capsule_manifest(d, _read_manifest_for_index)
                except ManifestTooLargeError as exc:
                    raise ReportTooLargeError(
                        f"run {d.name!r} was not compared: {exc} (NOVA_INDEX_MAX_MANIFEST_KB)"
                    ) from exc
                except Exception:  # noqa: BLE001
                    return d, {}
        return None, {}

    (dir_a, ma), (dir_b, mb) = _find(run_a), _find(run_b)
    for run_id, found in ((run_a, dir_a), (run_b, dir_b)):
        if not run_id or found is None:
            raise ReportNotFoundError(f"run not found: {run_id!r}")
    out = []
    for field in CAPSULE_COMPARE_FIELDS:
        va, vb = ma.get(field), mb.get(field)
        # An unreadable manifest leaves nothing to compare: not "unchanged".
        changed = va != vb if ma and mb else None
        if field in ("model_call_count", "tool_call_count"):
            va, vb = _compared_count(va), _compared_count(vb)
        # Compared as read: two different surrogates are both answered as U+FFFD.
        row = {"field": field, "value_a": encodable(va), "value_b": encodable(vb)}
        out.append({**row, "changed": changed})
    probes = [{"capsule_path": str(d)} for d in (dir_a, dir_b)]
    (seals or SealListing()).flag(probes)
    if any(p.get(SEAL_INVALID_FIELD) for p in probes):
        bad_a, bad_b = (bool(p.get(SEAL_INVALID_FIELD)) for p in probes)
        out.append(
            {"field": SEAL_INVALID_FIELD, "value_a": bad_a, "value_b": bad_b,
             "changed": bad_a != bad_b}
        )
    return CAPSULE_COMPARE_COLS, out


RELEASE_COMPARISON_COLS = [
    "suite_name", "score_a", "score_b", "delta", "regression", "evaluated", "reason",
]

#: The newest result of each suite for one version. Results can share a ``run_at``
#: (``eval/runner.py``); the one stored last is then the newest, as for the promote gate.
_LATEST_PER_SUITE_SQL = (
    "SELECT suite_name, score_json FROM ("
    "SELECT suite_name, score_json, ROW_NUMBER() OVER ("
    "PARTITION BY suite_name ORDER BY run_at DESC, rowid DESC) AS age "
    "FROM eval_results WHERE CASE WHEN json_valid(score_json) "
    "THEN json_extract(score_json, '$.novafabric_version') "
    "ELSE nova_recorded_version(score_json) END = ?"
    ") WHERE age = 1 LIMIT ?"
)


def _recorded_version(score_json: object) -> str | None:
    """The NovaFabric version of a record SQLite's JSON functions cannot read.

    ``json.dumps`` writes NaN and Infinity, which ``json_valid`` refuses. A row left
    out for that would let an older score of its suite stand in for it.
    """
    if not isinstance(score_json, str):
        return None
    try:
        parsed = json.loads(score_json)
    except (ValueError, RecursionError):
        return None
    version = parsed.get("novafabric_version") if isinstance(parsed, dict) else None
    return version if isinstance(version, str) else None


def _latest_per_suite(db_path: Path, version: str) -> list[Any]:
    """``_LATEST_PER_SUITE_SQL`` for *version*, at most one row over the report limit."""
    import sqlite3

    def query(con: sqlite3.Connection) -> list[Any]:
        con.row_factory = sqlite3.Row
        con.create_function("nova_recorded_version", 1, _recorded_version, deterministic=True)
        return con.execute(_LATEST_PER_SUITE_SQL, [version, MAX_REPORT_ROWS + 1]).fetchall()

    return read_database(db_path, query)


def report_release_comparison(
    db_path: Path | None,
    version_a: str,
    version_b: str,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Compare latest eval scores for two novafabric_version values.

    A row with no score on either side has ``evaluated`` false and a ``reason``;
    its ``regression`` false then says nothing about the suite.

    Raises:
        ReportNotFoundError: a version has no recorded eval result.
        ReportTooLargeError: a version has results for more suites than the row limit.
    """
    import json as _json

    def _latest_scores(version: str) -> dict[str, float | None]:
        rows: list[Any] = []
        if db_path and db_path.exists():
            try:
                rows = _latest_per_suite(db_path, version)
            except Exception as exc:  # noqa: BLE001 — only an absent table is empty
                _nothing_recorded(exc)
        if len(rows) > MAX_REPORT_ROWS:
            raise ReportTooLargeError(
                f"version {version!r} has results for more than {MAX_REPORT_ROWS:,} suites; "
                "no part of them is compared"
            )
        if not rows:
            raise ReportNotFoundError(
                f"no eval results recorded for NovaFabric version {version!r}; "
                "results stored without a version cannot be compared"
            )
        return {
            r["suite_name"]: finite_number(_json.loads(r["score_json"]).get("score"))
            for r in rows
        }

    scores_a = _latest_scores(version_a)
    scores_b = _latest_scores(version_b)
    out = []
    for suite in sorted(set(scores_a) | set(scores_b)):
        sa, sb = scores_a.get(suite), scores_b.get(suite)
        delta = round(sb - sa, 4) if sa is not None and sb is not None else None
        gaps = [
            f"no {'numeric score' if suite in scores else 'result'} for {version}"
            for version, scores, score in (
                (version_a, scores_a, sa), (version_b, scores_b, sb),
            )
            if score is None
        ]
        out.append({
            "suite_name": suite,
            "score_a": sa,
            "score_b": sb,
            "delta": delta,
            "regression": bool(delta is not None and delta < -0.01),
            "evaluated": delta is not None,
            "reason": "; ".join(gaps) or None,
        })
    return RELEASE_COMPARISON_COLS, out


# ── 11. Alert Digest (R4) ─────────────────────────────────────────────────────

ALERT_DIGEST_COLS = [
    "ts", "kind", "event_type", "severity_or_outcome", "endpoint_or_source", "detail",
]

#: Bounded scan window per source (ADR-0199 rule 1) — same tail-read helpers
#: the alerts router uses, so IO stays O(limit), never O(file).
ALERT_DIGEST_LIMIT = 1000


class ReportSourceUnreadableError(HTTPException):
    """503: a report's source exists but could not be read.

    An empty report built from a log nobody read would state "nothing
    happened". The detail names the source and a log reference
    (:func:`~novafabric.serve.safe_errors.client_error_text`), never the
    path or the exception text. Raised from a report builder, it reaches the
    client unchanged on both the data route and the HTML/PDF export.
    """

    def __init__(self, source: str, exc: BaseException) -> None:
        from novafabric.serve.safe_errors import client_error_text  # noqa: PLC0415

        self.source = source
        ref_text = client_error_text(exc, where=f"reading the {source}")
        super().__init__(status_code=503, detail=f"{source} unreadable: {ref_text}")


ALERTING_OFF_NOTE = (
    "No alert endpoint (NOVA_ALERTS_*) is configured on this server. Built-in sources "
    "record no alert without one, so an empty or short digest does not mean nothing failed."
)


def alert_digest_notes() -> list[str]:
    """What a reader of the alert digest must know before trusting its row count."""
    from novafabric.events.alerts import load_alerts_config_from_env

    return [] if load_alerts_config_from_env().enabled else [ALERTING_OFF_NOTE]


def report_alert_digest(
    from_ts: str | None = None,
    to_ts: str | None = None,
    limit: int = ALERT_DIGEST_LIMIT,
    *,
    cuts: list[str] | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Alert delivery outcomes + emitted ops.* events, newest first.

    Reads the same two sources as ``GET /api/alerts/recent`` via the shared
    row parsers in :mod:`novafabric.serve.routers.alerts`. ``kind`` is
    ``delivery`` (hash-chained audit log; ``severity_or_outcome`` carries the
    delivery outcome ``delivered``/``failed``) or ``emitted`` (durable events
    log; ``severity_or_outcome`` carries the event severity).

    A missing log is an empty source: nothing was recorded there. A log that
    exists but cannot be read, or alert configuration that cannot be loaded
    (so the logs cannot be located), raises :class:`ReportSourceUnreadableError`
    (503) — never an empty digest, the same rule as ``GET /api/alerts/recent``.
    Malformed lines inside a readable log are still skipped one by one.

    At most *limit* rows of each log are read, from its last ``MAX_ALERT_SCAN_BYTES``.
    When older alerts of the period may be missing for that reason, *cuts* gets a note,
    and another when a line that was read could not be parsed.
    """
    try:
        from novafabric.audit import resolve_audit_log_path
        from novafabric.events.alerts import load_alerts_config_from_env
        from novafabric.events.emitter import load_config_from_env
        from novafabric.serve.routers.alerts import (
            MAX_ALERT_SCAN_BYTES,
            delivery_rows,
            emitted_rows,
            parse_alert_ts,
        )

        alerts_cfg = load_alerts_config_from_env()
        events_cfg = load_config_from_env()
        audit_path = alerts_cfg.audit_log_path or resolve_audit_log_path()
    except Exception as exc:  # noqa: BLE001 — logs that cannot be located were not read
        raise ReportSourceUnreadableError("alert configuration", exc) from exc

    # A missing file yields no rows (tail_lines); any exception is a log that
    # exists and was not read.
    merged: list[dict[str, Any]] = []
    covered: set[str] = set()
    of_deliveries, of_events = TailBudget(MAX_ALERT_SCAN_BYTES), TailBudget(MAX_ALERT_SCAN_BYTES)

    def cut_in_period(rows: list[dict[str, Any]], budget: TailBudget) -> bool:
        # Rows are newest first: what was not read is older than the last of them.
        if not budget.cut and len(rows) <= limit:
            return False
        # Without a date it does not say that they are outside the period.
        return (
            not rows
            or parse_alert_ts(str(rows[-1].get("timestamp"))) == parse_alert_ts("")
            or bool(_filter_by_date(rows[-1:], from_ts, None, ts_field="timestamp"))
        )

    deliveries_cut = events_cut = False
    unreadable: list[int] = []
    try:
        merged, covered = delivery_rows(
            audit_path, limit + 1, budget=of_deliveries, unreadable=unreadable
        )
        deliveries_cut = cut_in_period(merged, of_deliveries)
        merged = merged[:limit]
    except Exception as exc:  # noqa: BLE001 — any read failure is reported
        raise ReportSourceUnreadableError("alert audit log", exc) from exc
    if events_cfg.log_path is not None:
        try:
            emitted = emitted_rows(
                events_cfg.log_path,
                covered,
                limit + 1,
                budget=of_events,
                unreadable=unreadable,
            )
            events_cut = cut_in_period(emitted, of_events)
            merged.extend(emitted[:limit])
        except Exception as exc:  # noqa: BLE001 — any read failure is reported
            raise ReportSourceUnreadableError("events log", exc) from exc
    merged.sort(key=lambda r: parse_alert_ts(str(r.get("timestamp", ""))), reverse=True)

    out: list[dict[str, Any]] = []
    for r in merged:
        is_delivery = r.get("outcome") != "emitted"
        if is_delivery:
            severity_or_outcome = r.get("outcome")
            endpoint_or_source = r.get("endpoint_id")
            detail = (
                f"severity={r.get('severity')} attempts={r.get('attempts')} "
                f"subject={r.get('subject')}"
            )
        else:
            severity_or_outcome = r.get("severity")
            endpoint_or_source = r.get("subject")
            detail = f"event_id={r.get('id')}"
        out.append({
            "ts": r.get("timestamp"),
            "kind": "delivery" if is_delivery else "emitted",
            "event_type": r.get("event_type"),
            "severity_or_outcome": severity_or_outcome,
            "endpoint_or_source": endpoint_or_source,
            "detail": detail,
        })
    out = _filter_by_date(out, from_ts, to_ts, ts_field="ts")
    if cuts is not None and (deliveries_cut or events_cut or len(out) > limit):
        cuts.append(
            f"Older alerts of this period are missing: at most {limit:,} rows are listed, from "
            f"the last {MAX_ALERT_SCAN_BYTES // 2**20} MiB of the alert audit log and of the "
            "events log. Choose a period that starts later to get a whole list."
        )
    if cuts is not None and deliveries_cut:
        cuts.append(
            "An alert listed as emitted may have a delivery that is older than the ones read."
        )
    if cuts is not None and unreadable:
        lines = "line" if len(unreadable) == 1 else "lines"
        cuts.append(
            f"{len(unreadable):,} {lines} of the alert audit log or the events log could not "
            "be read, so alerts of this period may be missing."
        )
    return ALERT_DIGEST_COLS, out[:limit]


# ── 12. API Key Inventory (R4) ────────────────────────────────────────────────

API_KEY_INVENTORY_COLS = [
    "key_id", "name_or_owner", "roles", "created_at",
    "expires_at", "last_used_at", "status",
]


def report_api_key_inventory(
    db_path: Path | None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Secret-free API-key inventory via the admin-keys projection helper.

    ``status`` is derived (active/revoked/expired) — it is not a stored
    column. Never hashes, never secrets; missing store → empty rows.
    It reads through the same ``list_keys`` as the Admin view, which needs no
    PyJWT. Nothing here turns an import or programming error into "no keys":
    the catch-all that used to wrap this call did exactly that on a
    ``novafabric[serve]`` install, so it is gone.
    """
    from novafabric.serve.routers.admin_keys import api_key_rows

    rows = api_key_rows(db_path)
    out: list[dict[str, Any]] = []
    for r in rows:
        roles = r.get("roles")
        out.append({
            "key_id": r.get("key_id"),
            "name_or_owner": r.get("owner"),
            "roles": ",".join(roles) if isinstance(roles, list) else roles,
            "created_at": r.get("created_at"),
            "expires_at": r.get("expires_at"),
            "last_used_at": r.get("last_used_at"),
            "status": r.get("status"),
        })
    return API_KEY_INVENTORY_COLS, out


# ── 13. Dashboard Audit (R4) ──────────────────────────────────────────────────

DASHBOARD_AUDIT_COLS = ["ts", "action", "cli_equivalent", "actor_token_fp", "result"]

#: Hard cap for the report (bounded tail read, ADR-0199 rule 1).
DASHBOARD_AUDIT_LIMIT = 5000


def report_dashboard_audit(
    action: str | None = None,
    limit: int = DASHBOARD_AUDIT_LIMIT,
    *,
    cuts: list[str] | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Recent dashboard-audit entries (Layer B mutations), newest first.

    Reads the append-only ``dashboard-audit.jsonl`` via the bounded
    :func:`novafabric.serve.audit.read_recent_tail` helper. Optional exact
    ``action`` filter. Missing log → empty rows. When the log goes further back than
    was read, *cuts* gets a note.
    """
    from novafabric.serve.audit import MAX_AUDIT_SCAN_BYTES, read_recent_tail

    most = min(limit, DASHBOARD_AUDIT_LIMIT)
    try:
        entries, older = read_recent_tail(
            limit=most, action=action or None, budget=TailBudget(MAX_AUDIT_SCAN_BYTES)
        )
    except Exception:  # noqa: BLE001
        return DASHBOARD_AUDIT_COLS, []
    if cuts is not None and older is not None:
        cuts.append(
            f"Only the newest entries were read: at most {most:,}, from the last "
            f"{MAX_AUDIT_SCAN_BYTES // 2**20} MiB of the log. Older ones"
            f"{' with this action may exist' if action else ' exist'}; the Audit view "
            "pages through all of them."
        )
    out = [
        {c: e.get(c) for c in DASHBOARD_AUDIT_COLS}
        for e in entries
    ]
    return DASHBOARD_AUDIT_COLS, out


# ── 14. Compliance Posture — Annex IV completeness (R4) ───────────────────────

COMPLIANCE_POSTURE_COLS = [
    "element_id", "title", "population_method", "completeness_flag",
]


def report_compliance_posture(
    capsule_dir: Path,
    run_id: str,
    deployment_id: str | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Which elements of NovaFabric's Annex IV checklist one run capsule fills.

    The Annex IV builder needs a capsule directory (``capsule.yaml``), so
    ``run_id`` is a required filter. ``deployment_id`` is a label echoed into
    the document; it defaults to the run id. Unknown run, invalid capsule, or
    an unavailable compliance module all degrade to empty rows — never a 500.
    """
    if not is_safe_path_segment(run_id):
        return COMPLIANCE_POSTURE_COLS, []
    try:
        from novafabric.compliance.export.annex_iv import AnnexIVExporter
        from novafabric.serve.capsule_loader import (
            confined_capsule_root,
            discover_capsule_dirs,
            load_capsule_manifest,
        )
    except Exception:  # noqa: BLE001 — optional compliance module absent
        return COMPLIANCE_POSTURE_COLS, []

    def _find(rid: str) -> Path | None:
        candidate = capsule_dir / rid
        if candidate.is_dir() and (candidate / "capsule.yaml").exists():
            confined = confined_capsule_root(candidate, capsule_dir)
            return None if confined is None else capsule_access.hold_capsule(confined)
        for d in discover_capsule_dirs(capsule_dir):
            try:
                m = load_capsule_manifest(d)
            except Exception:  # noqa: BLE001
                continue
            if m.get("run_id") == rid:
                return capsule_access.hold_capsule(d)
        return None

    capsule_path = _find(run_id)
    if capsule_path is None:
        return COMPLIANCE_POSTURE_COLS, []
    try:
        document = AnnexIVExporter().build_annex_iv_document(
            deployment_id=deployment_id or run_id,
            capsule_dir=capsule_path,
        )
    except Exception:  # noqa: BLE001
        return COMPLIANCE_POSTURE_COLS, []
    out = [
        {
            "element_id": e.element_id,
            "title": e.element_title,
            "population_method": e.population_method,
            "completeness_flag": e.completeness_flag,
        }
        for e in document.elements
    ]
    return COMPLIANCE_POSTURE_COLS, out
