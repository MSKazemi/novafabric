"""CLI commands for LLM cost reporting (cap-002, ADR-0066; estimate: ADR-0133)."""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any, Optional

import typer

from novafabric._oneline import printable
from novafabric.cli._capsule_check import require_readable_capsule, warn_skipped_lines

app = typer.Typer(
    help="Report LLM cost attribution per run.",
    no_args_is_help=True,
)


def _format_table(rows: list[dict[str, Any]]) -> str:
    """Render cost report rows as a plain-text table."""
    if not rows:
        return "(no data)"

    headers = ["date", "model_id", "total_usd", "prompt_tokens", "completion_tokens", "run_count"]
    col_widths = {h: len(h) for h in headers}
    for row in rows:
        for h in headers:
            col_widths[h] = max(col_widths[h], len(str(row.get(h, ""))))

    sep = "  "
    header_line = sep.join(h.ljust(col_widths[h]) for h in headers)
    divider = sep.join("-" * col_widths[h] for h in headers)
    lines = [header_line, divider]
    for row in rows:
        lines.append(
            sep.join(str(row.get(h, "")).ljust(col_widths[h]) for h in headers)
        )
    return "\n".join(lines)


def _format_csv(rows: list[dict[str, Any]]) -> str:
    """Render cost report rows as CSV."""
    if not rows:
        return ""
    headers = ["date", "model_id", "total_usd", "prompt_tokens", "completion_tokens", "run_count"]
    lines = [",".join(headers)]
    for row in rows:
        lines.append(",".join(str(row.get(h, "")) for h in headers))
    return "\n".join(lines)


def _report_notes(rows: list[dict[str, Any]]) -> list[str]:
    """What the report's sums leave out."""
    notes = []
    # Said even for an empty report: the only run may be the one not read.
    unreadable = getattr(rows, "unreadable_runs", 0)
    if unreadable is None:
        notes.append("could not check for runs whose model calls were not read")
    elif unreadable:
        notes.append(
            f"the model-calls.jsonl of {unreadable} run(s) could not be read, "
            "so the sums may leave their calls out"
        )
    if any("unpriced_calls" in r and r["unpriced_calls"] is None for r in rows):
        notes.append("could not check for unpriced calls; totals may be partial")
    for key, what in (
        ("unpriced_calls", "have no price, so total_usd is partial"),
        ("calls_without_tokens", "have no full token count, so token sums are partial"),
    ):
        count = sum(r.get(key) or 0 for r in rows)
        if count:
            notes.append(f"{count} call(s) {what}")
    return notes


@app.command("report")
def cost_report_cmd(
    tenant: str = typer.Option("default", "--tenant", help="Tenant identifier"),
    since_days: int = typer.Option(
        30, "--since-days", min=1, max=36_500, help="Days to look back"
    ),
    fmt: str = typer.Option(
        "table",
        "--format",
        help="Output format: table | json | csv",
    ),
) -> None:
    """Generate a per-run LLM cost attribution report.

    Breaks down token usage and estimated cost by model, run, and asset.
    Requires NOVA_CLICKHOUSE_URL to be set.

    Unpriced calls add 0.0 to total_usd, so 0.0 does not mean free. A warning
    on stderr counts them, and the calls with no full token count; JSON rows
    carry unpriced_calls and calls_without_tokens.

    Scope: single capsule or registry-wide.

    \b
    Examples:
      nova cost report
      nova cost report --tenant acme --since-days 7
      nova cost report --format json | jq .
      nova cost report --format csv > costs.csv
    """
    url = os.environ.get("NOVA_CLICKHOUSE_URL")
    if not url:
        typer.echo(
            "Error: NOVA_CLICKHOUSE_URL not set. "
            "Cost reporting requires ClickHouse. "
            "Set NOVA_CLICKHOUSE_URL=http://user:pass@host:8123/nova",
            err=True,
        )
        raise SystemExit(1)

    if fmt not in ("table", "json", "csv"):
        typer.echo(f"Error: unknown format {fmt!r}; choose table, json, or csv", err=True)
        raise SystemExit(1)

    try:
        from novafabric.cost.clickhouse_store import (  # noqa: PLC0415
            query_cost_report,
        )

        rows = query_cost_report(tenant_id=tenant, since_days=since_days)
    except RuntimeError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise SystemExit(1) from exc
    except Exception as exc:
        typer.echo(f"ClickHouse query failed: {exc}", err=True)
        raise SystemExit(1) from exc

    for note in _report_notes(rows):
        typer.echo(f"Warning: {note}", err=True)  # stdout keeps its shape

    if fmt == "json":
        typer.echo(json.dumps(rows, default=str))
    elif fmt == "csv":
        typer.echo(_format_csv(rows))
    else:
        if not rows:
            typer.echo(f"No cost data for tenant={tenant!r} in the last {since_days} days.")
        else:
            typer.echo(f"Cost report — tenant={tenant!r}, last {since_days} days\n")
            typer.echo(_format_table(rows))


# ---------------------------------------------------------------------------
# nova cost estimate — offline, per-capsule (ADR-0133, experimental)
# ---------------------------------------------------------------------------


def _format_estimate_table(rows: list[dict[str, Any]]) -> str:
    headers = ["model_id", "basis", "layer", "currency", "calls", "amount"]
    widths = {h: len(h) for h in headers}
    for row in rows:
        for h in headers:
            widths[h] = max(widths[h], len(str(row.get(h, ""))))
    sep = "  "
    lines = [
        sep.join(h.ljust(widths[h]) for h in headers),
        sep.join("-" * widths[h] for h in headers),
    ]
    lines.extend(
        sep.join(str(row.get(h, "")).ljust(widths[h]) for h in headers) for row in rows
    )
    return "\n".join(lines)


@app.command("estimate")
def cost_estimate_cmd(
    capsule_dir: Path = typer.Argument(
        ..., help="Capsule directory containing model-calls.jsonl."
    ),
    pricing_catalog: Optional[Path] = typer.Option(
        None,
        "--pricing-catalog",
        help="Explicit pricing catalog file (highest-precedence layer).",
    ),
    at: Optional[str] = typer.Option(
        None, "--at", help="Price as of DATE (YYYY-MM-DD); default: today."
    ),
    fmt: str = typer.Option("table", "--format", help="Output format: table | json"),
) -> None:
    """Offline cost for one capsule's model calls (ADR-0133, experimental).

    Fully local — no ClickHouse, no server, no network. Each call's recorded
    ``nova.cost`` is reported verbatim (basis=recorded; never overwritten or
    recomputed). Calls without a recorded cost are priced from the merged
    local pricing catalog and labeled basis=estimated; models absent from
    every catalog layer stay unpriced (cost 0.0, exactly as before).

    \b
    Examples:
      nova cost estimate ~/.novafabric/capsules/<run_id>
      nova cost estimate ./capsule --pricing-catalog ./pricing.yaml --format json
    """
    from novafabric._capsule_incomplete import (  # noqa: PLC0415
        is_unfinished_capture,
        unredacted_capsule_message,
    )
    from novafabric.cost.pricing_catalog import (  # noqa: PLC0415 — keep CLI import light
        UNNAMED_MODEL,
        PricingCatalogError,
        charge_gaps,
        cost_for_model_call_record,
        load_catalog_file,
        load_merged_catalog,
        resolve_entry,
    )
    from novafabric.cost.usage_breakdown import distinct_token_count  # noqa: PLC0415

    if fmt not in ("table", "json"):
        typer.echo(f"Error: unknown format {fmt!r}; choose table or json", err=True)
        raise SystemExit(1)
    at_date: date | None = None
    if at is not None:
        try:
            at_date = date.fromisoformat(at)
        except ValueError:
            typer.echo(f"Error: --at must be a YYYY-MM-DD date, got {at!r}", err=True)
            raise SystemExit(1) from None
    if not capsule_dir.is_dir():
        typer.echo(f"Error: capsule directory not found: {capsule_dir}", err=True)
        raise SystemExit(1)
    if is_unfinished_capture(capsule_dir):
        problem = unredacted_capsule_message("nova cost estimate", capsule_dir)
        typer.echo(f"Error: {problem}", err=True)
        raise SystemExit(1)
    require_readable_capsule(
        capsule_dir, "nova cost estimate", records=("model-calls.jsonl",)
    )
    if pricing_catalog is not None:
        try:
            load_catalog_file(pricing_catalog)
        except PricingCatalogError as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise SystemExit(1) from exc

    catalog = load_merged_catalog(explicit=pricing_catalog)
    for warning in catalog.warnings:
        typer.echo(f"Warning: {warning}", err=True)

    calls_path = capsule_dir / "model-calls.jsonl"
    grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    totals: dict[tuple[str, str], float] = {}
    call_count = 0
    distinct_total = 0
    unknown_reasons: dict[str, int] = {}
    if os.path.lexists(calls_path):
        from novafabric.capture.record_roles import read_logical_model_calls

        # ADR-0305: one row per logical call -- the wire hook's transport
        # records under an SDK call are not calls of their own. A stream that is
        # present but unusable (a link, FIFO, directory) raises
        # CapsuleRequiredFileError: never a $0 report for calls nobody read.
        for record in read_logical_model_calls(calls_path, required=True):
            call_count += 1
            distinct, reason = distinct_token_count(record)
            if distinct is None:
                unknown_reasons[str(reason)] = unknown_reasons.get(str(reason), 0) + 1
            else:
                distinct_total += distinct
            model = record.get("gen_ai.response.model") or record.get(
                "gen_ai.request.model"
            )
            model_id = model if isinstance(model, str) and model else UNNAMED_MODEL
            cost = cost_for_model_call_record(record, catalog, at=at_date)
            if cost is None:
                key = (model_id, "unpriced", "", "")
                row = grouped.setdefault(
                    key,
                    {
                        "model_id": model_id,
                        "basis": "unpriced",
                        "layer": "",
                        "currency": "",
                        "calls": 0,
                        "amount": "",
                    },
                )
                row["calls"] += 1
                continue
            basis = cost["basis"]
            currency = cost["currency"]
            layer = cost.get("pricing_source_layer", "")
            key = (model_id, basis, currency, layer)
            row = grouped.setdefault(
                key,
                {
                    "model_id": model_id,
                    "basis": basis,
                    "layer": layer,
                    "currency": currency,
                    "calls": 0,
                    "amount": 0.0,
                },
            )
            row["calls"] += 1
            # Sum unrounded; round once below. Rounding the running sum lost
            # every call priced under 5e-7 (10,000 calls at 4e-7 summed to 0).
            row["amount"] += cost["amount"]
            # The model that was priced: the requested alias when the catalog has no
            # entry for the reported one.
            resolved = resolve_entry(catalog, cost.get("model_id", model_id), at=at_date)
            if basis == "estimated" and resolved is not None:
                for name, found in zip(
                    ("uncharged_usage_types", "double_charged_usage_types"),
                    charge_gaps(record, resolved.entry),
                    strict=True,
                ):
                    if found:
                        row[name] = sorted({*row.get(name, []), *found})
            totals_key = (basis, currency)
            totals[totals_key] = totals.get(totals_key, 0.0) + cost["amount"]
        warn_skipped_lines(capsule_dir, ("model-calls.jsonl",), "the estimate")

    for row in grouped.values():
        if isinstance(row["amount"], float):
            row["amount"] = round(row["amount"], 6)
    totals = {key: round(amount, 6) for key, amount in totals.items()}
    rows = sorted(grouped.values(), key=lambda r: (r["model_id"], r["basis"]))
    unpriced_calls = sum(r["calls"] for r in rows if r["basis"] == "unpriced")
    unknown = sum(unknown_reasons.values())
    # Unknown stays unknown: no total when any call, or every call, is missing.
    distinct_known = call_count > 0 and unknown == 0
    distinct_tokens = {
        "total": distinct_total if distinct_known else None,
        "calls_counted": call_count - unknown,
        "calls_unknown": unknown,
        "unknown_reasons": dict(sorted(unknown_reasons.items())),
    }
    if fmt == "json":
        payload = {
            "capsule_dir": str(capsule_dir),
            "calls": call_count,
            # The totals leave these calls out: non-zero makes them lower bounds.
            "unpriced_calls": unpriced_calls,
            "distinct_tokens": distinct_tokens,
            "pricing_catalog_digest": catalog.digest,
            "rows": rows,
            "totals": [
                {"basis": basis, "currency": currency, "amount": amount}
                for (basis, currency), amount in sorted(totals.items())
            ],
        }
        typer.echo(json.dumps(payload, indent=2))
        return
    if not rows:
        typer.echo("(no model calls)")
        return
    typer.echo(_format_estimate_table(rows))
    typer.echo("")
    for (basis, currency), amount in sorted(totals.items()):
        typer.echo(f"{basis} total: {amount:g} {currency}")
    if unpriced_calls:
        typer.echo(
            f"partial: {unpriced_calls} of {call_count} call(s) have no price or "
            "incomplete usage and are in no total"
        )
    if distinct_known:
        typer.echo(f"distinct tokens: {distinct_total}")
    else:
        why = ", ".join(f"{r} ({n})" for r, n in sorted(unknown_reasons.items()))
        typer.echo(f"distinct tokens: unknown for {unknown} of {call_count} call(s): {why}")
    for row in rows:
        for name, label in (
            ("uncharged_usage_types", "not charged"),
            ("double_charged_usage_types", "charged twice"),
        ):
            if name in row:
                typer.echo(printable(f"{row['model_id']}: {label}: {', '.join(row[name])}"))
    typer.echo(
        "estimated amounts are derived from the local pricing catalog "
        f"({catalog.digest}) — estimates, not billing records"
    )
