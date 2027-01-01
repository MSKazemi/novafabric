"""ClickHouse-backed cost aggregation store.

Reads model call token counts from capsule model-calls.jsonl files,
writes cost events to ClickHouse, and queries aggregated cost reports.
cap-002 / ADR-0066.

Schema changes in this version:
- Main table ``nova.cost_events`` remains ``MergeTree`` (raw events).
- New materialized view ``nova.cost_by_model_mv`` uses
  ``AggregatingMergeTree`` for per-tenant/model/date aggregates, allowing
  efficient incremental computation and low-latency ``sumMerge`` queries.
- New ``query_cost_report()`` queries the MV for the CLI/dashboard cost report.
"""

from __future__ import annotations

import logging
import os
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from novafabric._capsule_fs import (
    CapsuleEntryError,
    capsule_roots_held,
    check_capsule_root_pins,
)
from novafabric._safe_path import is_reserved_store_name
from novafabric.cost.pricing_catalog import (
    UNNAMED_MODEL,
    load_merged_catalog,
    tokens_incomplete,
    usd_cost_for_model_call_record,
)

log = logging.getLogger(__name__)

_CAPSULE_SUFFIX = "/model-calls.jsonl"


def require_clickhouse_connect() -> None:
    """Fail with an actionable hint when ``clickhouse-connect`` is absent.

    ADR-0222 moved ``clickhouse-connect`` out of ``[project.dependencies]``, so
    a plain ``pip install novafabric`` no longer ships it.  Without this guard
    the only signal a user gets is a bare ``ModuleNotFoundError: No module
    named 'clickhouse_connect'``, which names no remedy.  Mirrors the
    ``_require_clickhouse()`` hint in
    ``evidence_fabric/clickhouse_accumulator.py``.
    """
    try:
        import clickhouse_connect  # noqa: F401, PLC0415
    except ImportError as exc:
        raise ImportError(
            "clickhouse-connect is required for ClickHouse cost attribution. "
            "Install it with: pip install novafabric[clickhouse]"
        ) from exc


def connection_target(url: str) -> dict[str, Any]:
    """Host, port and TLS for a ClickHouse URL.

    ``clickhouse_connect`` is given these, not the URL, so it does not see the scheme:
    without ``secure`` it uses TLS on ports 443 and 8443 only.
    """
    p = urlparse(url)
    secure = p.scheme in ("https", "clickhouses")
    target: dict[str, Any] = {
        "host": p.hostname or "localhost",
        "port": p.port or (8443 if secure else 8123),
    }
    if secure:
        target["secure"] = True
    return target


def _parse_url(url: str) -> dict[str, Any]:
    """Parse NOVA_CLICKHOUSE_URL into clickhouse_connect kwargs."""
    p = urlparse(url)
    return {
        **connection_target(url),
        "username": p.username or "default",
        "password": p.password or "",
        "database": (p.path or "/nova").lstrip("/") or "nova",
    }


# ---------------------------------------------------------------------------
# DDL — raw events table + AggregatingMergeTree materialized view
# ---------------------------------------------------------------------------

_DDL_DATABASE = "CREATE DATABASE IF NOT EXISTS nova;"

_DDL_COST_EVENTS = """\
CREATE TABLE IF NOT EXISTS nova.cost_events (
    run_id        String,
    capsule_id    String,
    model_call_id String,
    tenant_id     String DEFAULT 'default',
    model_id      String,
    provider      String,
    input_tokens  UInt64,
    output_tokens UInt64,
    cached_tokens UInt64,
    cost_usd      Float64,
    -- ADR-0234 D2. `cost_usd` is non-nullable and `_estimate_cost` returns 0.0
    -- for a model with no catalog price, so without this flag an unpriced call
    -- and a free call are the same row, and `sum(cost_usd)` reports an unpriced
    -- run as $0.00 — which an operator reads as free. `priced = 0` marks a cost
    -- that was never established, so an aggregate can say so instead of
    -- contradicting the capsule schema's "skipped, never counted as 0".
    priced        UInt8 DEFAULT 1,
    -- 0 = the call's token counts are absent or partial; the columns hold 0 or
    -- the part that was reported, so a sum over them is a lower bound.
    tokens_reported UInt8 DEFAULT 1,
    recorded_at   DateTime DEFAULT now()
) ENGINE = MergeTree()
ORDER BY (tenant_id, recorded_at, run_id, model_call_id);
"""

# Materialized view using AggregatingMergeTree for incremental aggregation.
# Data flows: nova.cost_events → nova.cost_by_model_mv (auto-populated).
_DDL_COST_MV = """\
CREATE MATERIALIZED VIEW IF NOT EXISTS nova.cost_by_model_mv
ENGINE = AggregatingMergeTree()
ORDER BY (tenant_id, model_id, date)
POPULATE
AS SELECT
    tenant_id,
    model_id,
    toDate(recorded_at)                       AS date,
    sumState(cost_usd)                        AS total_usd_state,
    sumState(toFloat64(input_tokens))         AS prompt_tokens_state,
    sumState(toFloat64(output_tokens))        AS completion_tokens_state,
    countState()                              AS run_count_state
FROM nova.cost_events
GROUP BY tenant_id, model_id, toDate(recorded_at);
"""

# Runs whose model calls could not be read, so a report can say its sums may
# leave them out. The latest row per run wins; a later good read writes unread=0.
_DDL_UNREAD_RUNS = """\
CREATE TABLE IF NOT EXISTS nova.cost_unread_runs (
    tenant_id    String,
    run_id       String,
    unread       UInt8,
    last_written DateTime,
    seen_at      DateTime64(6) DEFAULT now64(6)
) ENGINE = ReplacingMergeTree(seen_at)
ORDER BY (tenant_id, run_id);
"""

_DDL_STATEMENTS = [_DDL_DATABASE, _DDL_COST_EVENTS, _DDL_COST_MV, _DDL_UNREAD_RUNS]

# Incremental migrations: columns added after the initial schema.
# Each entry is idempotent — ADD COLUMN IF NOT EXISTS is safe to re-run.
_MIGRATIONS: list[str] = [
    "ALTER TABLE nova.cost_events ADD COLUMN IF NOT EXISTS tenant_id String DEFAULT 'default';",
    "ALTER TABLE nova.cost_events ADD COLUMN IF NOT EXISTS capsule_id String DEFAULT '';",
    # ADR-0234 D2. Existing rows default to 1 (priced). That is the only safe
    # backfill: those rows were written before the flag existed, so whether the
    # model was priced at the time is unrecoverable, and defaulting them to 0
    # would fabricate an unpriced verdict for data that may well have been
    # priced. Rows written from here on carry the truth.
    "ALTER TABLE nova.cost_events ADD COLUMN IF NOT EXISTS priced UInt8 DEFAULT 1;",
    # Rows written before this flag default to 1, as for ``priced``.
    "ALTER TABLE nova.cost_events ADD COLUMN IF NOT EXISTS tokens_reported UInt8 DEFAULT 1;",
]


def ensure_schema() -> None:
    """Create tables/views and apply incremental migrations.

    Called once at nova serve startup when NOVA_CLICKHOUSE_URL is set.
    Safe to call multiple times — all statements are idempotent.
    Logs a warning and returns on any error so serve starts regardless.
    """
    try:
        client = _get_client()
        for stmt in _MIGRATIONS:
            stmt = stmt.strip()
            if stmt:
                client.command(stmt)
        log.info("novafabric: ClickHouse schema verified / migrated OK")
    except Exception as exc:
        log.warning("novafabric: ClickHouse schema check failed (non-fatal): %s", exc)


def _get_client() -> Any:
    require_clickhouse_connect()
    import clickhouse_connect  # no stubs (mypy override in pyproject)

    url = os.environ.get("NOVA_CLICKHOUSE_URL", "")
    if not url:
        raise RuntimeError("NOVA_CLICKHOUSE_URL not set")
    kwargs = _parse_url(url)
    client = clickhouse_connect.get_client(**kwargs)
    # Ensure the database, table, and MV exist; all CREATE IF NOT EXISTS.
    for stmt in _DDL_STATEMENTS:
        stmt = stmt.strip()
        if stmt:
            client.command(stmt)
    return client


def ingest_capsule(run_id: str, capsule_dir: Path, tenant_id: str = "default") -> int:
    """Read model-calls.jsonl from a capsule dir and push events to ClickHouse.

    Returns the number of rows inserted.  Skips runs already present in
    ClickHouse (idempotent via deduplication on run_id + model_call_id).

    Raises:
        CapsuleRequiredFileError: ``model-calls.jsonl`` is present but is a link,
            a special file or unreadable. A run without one inserts nothing.
    """
    from novafabric.capture.record_roles import read_logical_model_calls

    mcalls_path = capsule_dir / "model-calls.jsonl"
    try:
        mcalls_path.lstat()
    except FileNotFoundError:
        return 0
    # ADR-0305: one cost event per logical call; transport records are skipped.
    # Required: an unreadable file is a failed run, never a run with no calls.
    try:
        events = read_logical_model_calls(mcalls_path, required=True)
    except (CapsuleEntryError, OSError):
        _mark_unread(run_id, mcalls_path, tenant_id)
        raise

    # A held capsule that changed while it was read: nothing of it is sent.
    check_capsule_root_pins(operation="cost ingest")
    client = _get_client()
    _clear_unread(client, run_id, tenant_id)

    # Check which model_call_ids are already in ClickHouse for this run
    # _get_client() has just run the CREATE ... IF NOT EXISTS DDL, so the table exists. A
    # failure here (timeout, network blip) is therefore NOT "no rows yet": swallowing it
    # inserted every model call of the run again into a plain MergeTree and doubled
    # sum(cost_usd), silently, on every 120 s auto-ingest tick (review misc-2-09). Let it
    # raise; ingest_all_capsules records the run as failed (-1) and retries next tick.
    result = client.query(
        "SELECT model_call_id FROM nova.cost_events WHERE run_id = {run_id:String}",
        parameters={"run_id": run_id},
    )
    existing = {row[0] for row in result.result_rows}

    rows: list[tuple[Any, ...]] = []
    catalog = load_merged_catalog()
    for ev in events:
        call_id: str = ev.get("model_call_id", "")
        if call_id in existing:
            continue

        # "" for a call that names no model: the column is non-nullable, and a
        # null or non-string name would fail the insert of the whole run.
        named = ev.get("gen_ai.response.model") or ev.get("gen_ai.request.model")
        model = named if isinstance(named, str) else ""
        provider: str = ev.get("gen_ai.system", "unknown")
        input_tokens = int(ev.get("gen_ai.usage.input_tokens", 0))
        output_tokens = int(ev.get("gen_ai.usage.output_tokens", 0))
        # ADR-0132: the optional nova.usage block carries the per-type
        # breakdown; cached_tokens feeds the (pre-existing) column.
        # The column is non-nullable, so unknown is stored as 0 here —
        # the capsule record stays the source of truth for absent vs zero.
        nova_usage = ev.get("nova.usage")
        cached_tokens = 0
        if isinstance(nova_usage, dict):
            raw_cached = nova_usage.get("cached_tokens")
            if isinstance(raw_cached, int) and not isinstance(raw_cached, bool):
                cached_tokens = max(raw_cached, 0)
        # A recorded nova.cost amount wins; else the call is priced as `nova
        # cost estimate` prices it (ADR-0133). ADR-0234 D2: record *whether* a
        # figure was established, because 0.0 is also a legitimate cost.
        usd = usd_cost_for_model_call_record(ev, catalog)
        cost_usd, priced = (0.0, 0) if usd is None else (usd, 1)
        capsule_id: str = ev.get("capsule_id", run_id)

        rows.append(
            (
                run_id,
                capsule_id,
                call_id,
                tenant_id,
                model,
                provider,
                input_tokens,
                output_tokens,
                cached_tokens,
                cost_usd,
                priced,
                0 if tokens_incomplete(ev) else 1,
            )
        )

    if not rows:
        return 0

    client.insert(
        "nova.cost_events",
        rows,
        column_names=[
            "run_id",
            "capsule_id",
            "model_call_id",
            "tenant_id",
            "model_id",
            "provider",
            "input_tokens",
            "output_tokens",
            "cached_tokens",
            "cost_usd",
            "priced",
            "tokens_reported",
        ],
    )
    log.info("cost: ingested %d model-call rows for run %s", len(rows), run_id)
    return len(rows)


def _mark_unread(run_id: str, mcalls_path: Path, tenant_id: str) -> None:
    """Record that *run_id*'s model calls were not read. Best effort: never raises."""
    try:
        try:
            found = mcalls_path.lstat()
        except OSError:
            found = None
        # A regular file is dated by its last write, so an old one leaves the
        # report window. A link or special file has no date to trust.
        written = (
            found.st_mtime
            if found is not None and stat.S_ISREG(found.st_mode)
            else time.time()
        )
        _get_client().insert(
            "nova.cost_unread_runs",
            [(tenant_id, run_id, 1, datetime.fromtimestamp(written, tz=timezone.utc))],
            column_names=["tenant_id", "run_id", "unread", "last_written"],
        )
    except Exception as exc:  # noqa: BLE001 — the read failure is what gets raised
        log.warning("cost: could not record unread run %s: %s", run_id, exc)


def _clear_unread(client: Any, run_id: str, tenant_id: str) -> None:
    """Withdraw an earlier unread mark; writes nothing for a run that has none."""
    try:
        client.command(
            """
            INSERT INTO nova.cost_unread_runs (tenant_id, run_id, unread, last_written)
            SELECT tenant_id, run_id, 0, last_written
            FROM nova.cost_unread_runs FINAL
            WHERE tenant_id = {tenant_id:String} AND run_id = {run_id:String}
              AND unread = 1
            """,
            parameters={"tenant_id": tenant_id, "run_id": run_id},
        )
    except Exception as exc:  # noqa: BLE001 — a stale mark only over-states the gap
        log.warning("cost: could not clear unread mark of run %s: %s", run_id, exc)


def _unread_run_count(
    client: Any, tenant_id: str, days: int, run_id: str | None = None
) -> int | None:
    """Runs of the window whose model calls were not read; ``None`` if unknown."""
    run_filter = " AND run_id = {run_id:String}" if run_id else ""
    sql = f"""
        SELECT count()
        FROM nova.cost_unread_runs FINAL
        WHERE tenant_id = {{tenant_id:String}}
          AND unread = 1
          AND toDate(last_written) >= today() - toIntervalDay(toInt32({{days:Int32}}))
          {run_filter}
    """
    params: dict[str, Any] = {"tenant_id": tenant_id, "days": days}
    if run_id:
        params["run_id"] = run_id
    try:
        # command() returns the single value of a one-cell result.
        count = client.command(sql, parameters=params)
    except Exception as exc:  # noqa: BLE001 — the report still stands, unchecked
        log.warning("cost: unread runs could not be counted: %s", exc)
        return None
    return count if isinstance(count, int) else None


def ingest_all_capsules(
    capsules_root: Path, tenant_id: str = "default"
) -> dict[str, int]:
    """Scan every capsule directory under *capsules_root* and ingest any not yet in ClickHouse.

    *capsules_root* is the capsule store itself (``nova serve --capsule-dir``), not
    ``$NOVAFABRIC_HOME``. Returns a mapping of run_id → rows_inserted (0 = already up to
    date, -1 = failed).
    """
    if not capsules_root.is_dir():
        return {}

    results: dict[str, int] = {}
    for capsule_dir in sorted(capsules_root.iterdir()):
        # A scan never lists a linked entry (novafabric._capsule_fs).
        if (
            capsule_dir.is_symlink()
            or not capsule_dir.is_dir()
            or is_reserved_store_name(capsule_dir.name)
        ):
            continue
        run_id = capsule_dir.name
        try:
            with capsule_roots_held(capsule_dir):
                n = ingest_capsule(run_id, capsule_dir, tenant_id=tenant_id)
            results[run_id] = n
        except Exception as exc:
            log.warning("cost: failed to ingest run %s: %s", run_id, exc)
            results[run_id] = -1
    return results


def cost_report(
    run_id: str | None = None,
    days: int = 7,
    tenant_id: str = "default",
) -> dict[str, Any]:
    """Query ClickHouse for aggregated cost data.

    Returns a dict matching the /api/cost/report response schema.
    Queries the raw ``nova.cost_events`` table, for one tenant: the store is
    tenancy-aware (``serve/tenancy.py``), so a report without the predicate would
    add every tenant's spend together (review misc-2-09).
    """
    client = _get_client()

    base_filter = (
        "tenant_id = {tenant_id:String}"
        " AND recorded_at >= now() - toIntervalDay(toInt32({days:Int32}))"
    )
    params: dict[str, Any] = {"days": days, "tenant_id": tenant_id}

    if run_id:
        base_filter += " AND run_id = {run_id:String}"
        params["run_id"] = run_id

    totals_sql = f"""
        SELECT
            sum(input_tokens)  AS total_input,
            sum(output_tokens) AS total_output,
            sum(cached_tokens) AS total_cached,
            sum(cost_usd)      AS total_cost,
            count()            AS total_calls,
            countIf(priced = 0) AS unpriced_calls,
            countIf(tokens_reported = 0) AS calls_without_tokens
        FROM nova.cost_events
        WHERE {base_filter}
    """
    by_model_sql = f"""
        SELECT
            model_id,
            provider,
            sum(input_tokens)  AS input_tokens,
            sum(output_tokens) AS output_tokens,
            sum(cached_tokens) AS cached_tokens,
            sum(cost_usd)      AS cost_usd,
            count()            AS calls
        FROM nova.cost_events
        WHERE {base_filter}
        GROUP BY model_id, provider
        ORDER BY cost_usd DESC
        LIMIT 50
    """

    totals_res = client.query(totals_sql, parameters=params)
    totals_row = (
        totals_res.result_rows[0] if totals_res.result_rows else (0, 0, 0, 0.0, 0, 0, 0)
    )
    # ADR-0234 D2: an unpriced call contributed cost_usd = 0.0 because no price
    # is known, not because it was free. Read per-call coverage so the report can
    # say so. A row too short to carry the counts is an unchecked answer, never
    # an assumption that everything was priced.
    coverage_checked = len(totals_row) >= 6
    total_calls = int(totals_row[4]) if coverage_checked else 0
    unpriced_calls = int(totals_row[5]) if coverage_checked else 0
    priced_calls = total_calls - unpriced_calls
    unpriced_models: list[str] = []
    if coverage_checked and unpriced_calls:
        # Its own query: unpriced models cost 0, so they sort last and the
        # by-model LIMIT 50 below would drop exactly the rows that matter.
        unpriced_res = client.query(
            f"""
            SELECT model_id, count() AS calls
            FROM nova.cost_events
            WHERE {base_filter} AND priced = 0
            GROUP BY model_id
            ORDER BY model_id
            """,
            parameters=params,
        )
        unpriced_models = sorted(str(r[0] or UNNAMED_MODEL) for r in unpriced_res.result_rows)

    by_model_res = client.query(by_model_sql, parameters=params)
    by_model = [
        {
            "model_id": row[0] or UNNAMED_MODEL,
            "provider": row[1],
            "input_tokens": row[2],
            "output_tokens": row[3],
            "cached_tokens": row[4],
            "cost_usd": round(float(row[5]), 6),
            "calls": row[6],
        }
        for row in by_model_res.result_rows
    ]

    # With nothing priced, the sum is not a cost: null, never $0.00.
    cost_usd: float | None = round(float(totals_row[3]), 6)
    if coverage_checked and unpriced_calls and not priced_calls:
        cost_usd = None

    unread = _unread_run_count(client, tenant_id, days, run_id)

    return {
        "ok": True,
        "backend": "clickhouse",
        # Runs whose calls could not be read; ``None`` if that was not checked.
        "unreadable_runs": unread,
        "pricing_coverage_checked": coverage_checked,
        "priced_calls": priced_calls,
        "unpriced_calls": unpriced_calls,
        "unpriced_models": unpriced_models,
        "run_id": run_id,
        "days": days,
        "totals": {
            "input_tokens": int(totals_row[0]),
            "completion_tokens": int(totals_row[1]),
            # ADR-0132: cached (prompt-cache read) usage type in the report.
            # ClickHouse stores unknown as 0 (non-nullable column); the capsule
            # nova.usage / usage_totals blocks remain the absent-vs-zero truth.
            "cached_tokens": int(totals_row[2]),
            "cost_usd": cost_usd,
            **(
                {
                    "calls_without_tokens": int(totals_row[6]),
                    "tokens_are_lower_bound": bool(totals_row[6]),
                }
                if len(totals_row) > 6
                else {}
            ),
            **(
                {"unreadable_runs": unread, "tokens_are_lower_bound": True}
                if unread
                else {}
            ),
        },
        "by_model": by_model,
    }


class CostReportRows(list[dict[str, Any]]):
    """Report rows, plus the runs that may be missing from their sums."""

    #: Runs whose model calls could not be read; ``None`` if that was not checked.
    unreadable_runs: int | None = None


def query_cost_report(
    tenant_id: str = "default",
    since_days: int = 30,
) -> CostReportRows:
    """Query the AggregatingMergeTree MV for cost breakdown by model and date.

    Queries ``nova.cost_by_model_mv`` using ``sumMerge`` / ``countMerge``
    to combine partial aggregation states across ClickHouse parts.

    Args:
        tenant_id:  Tenant to filter by (default: "default").
        since_days: Number of days to look back (default: 30).

    Returns:
        List of dicts with keys: model_id, date, total_usd, prompt_tokens,
        completion_tokens, call_count, run_count.  Ordered by date DESC,
        total_usd DESC.  ``call_count`` is the number of model calls recorded;
        ``run_count`` is the same number under its original, misleading name
        (it was always ``countMerge`` over call rows) and is kept because it is
        a public CSV/JSON field.

        ``unpriced_calls`` and ``calls_without_tokens`` count the calls that add
        nothing (or only part) to the sums; both are ``None`` when unreadable.

    Raises:
        RuntimeError: if NOVA_CLICKHOUSE_URL is not set.
    """
    client = _get_client()

    sql = """
        SELECT
            model_id,
            date,
            sumMerge(total_usd_state)           AS total_usd,
            toUInt64(sumMerge(prompt_tokens_state))      AS prompt_tokens,
            toUInt64(sumMerge(completion_tokens_state))  AS completion_tokens,
            countMerge(run_count_state)         AS run_count
        FROM nova.cost_by_model_mv
        WHERE tenant_id = {tenant_id:String}
          AND date >= today() - toIntervalDay(toInt32({since_days:Int32}))
        GROUP BY model_id, date
        ORDER BY date DESC, total_usd DESC
    """

    result = client.query(
        sql,
        parameters={"tenant_id": tenant_id, "since_days": since_days},
    )

    # Nothing to qualify in an empty report.
    gaps = _report_gaps(client, tenant_id, since_days) if result.result_rows else {}
    rows = CostReportRows()
    rows.unreadable_runs = _unread_run_count(client, tenant_id, since_days)
    for row in result.result_rows:
        gap = None if gaps is None else gaps.get((row[0], str(row[1])), (0, 0))
        rows.append(
            {
                "model_id": row[0] or UNNAMED_MODEL,
                "date": str(row[1]),
                "total_usd": round(float(row[2]), 6),
                "prompt_tokens": int(row[3]),
                "completion_tokens": int(row[4]),
                "call_count": int(row[5]),
                "run_count": int(row[5]),
                "unpriced_calls": None if gap is None else gap[0],
                "calls_without_tokens": None if gap is None else gap[1],
            }
        )
    return rows


def _report_gaps(
    client: Any, tenant_id: str, since_days: int
) -> dict[tuple[str, str], tuple[int, int]] | None:
    """``(unpriced, without tokens)`` per (model, date); ``None`` if unreadable.

    The materialized view carries neither flag, so they come from the raw table.
    """
    sql = """
        SELECT
            model_id,
            toDate(recorded_at)           AS date,
            countIf(priced = 0)           AS unpriced_calls,
            countIf(tokens_reported = 0)  AS calls_without_tokens
        FROM nova.cost_events
        WHERE tenant_id = {tenant_id:String}
          AND toDate(recorded_at) >= today() - toIntervalDay(toInt32({since_days:Int32}))
        GROUP BY model_id, date
    """
    try:
        result = client.query(
            sql, parameters={"tenant_id": tenant_id, "since_days": since_days}
        )
        return {
            (model, str(date)): (int(unpriced), int(no_tokens))
            for model, date, unpriced, no_tokens in result.result_rows
        }
    except Exception as exc:  # noqa: BLE001 — a table from before these columns
        log.warning("cost: could not read unpriced calls: %s", exc)
        return None
