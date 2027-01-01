"""Report catalog + HTML/PDF export routes (ADR-0200/0201, ADR-0183 pattern).

- ``GET /api/reports/catalog`` — the report registry serialized for the web
  client (identity, filters, chart specs), the single source of truth the
  ReportsTab reads for preview charts.
- ``GET /api/reports/{report_id}/export?format=html|pdf`` — a self-contained
  report artifact with an inline-SVG chart where the registry declares one.
  HTML needs nothing; PDF lazily imports WeasyPrint (optional extra) and
  degrades to ``501`` with the install hint when absent, mirroring the
  compliance renderer's pattern, and to ``501`` with a system-library hint
  when WeasyPrint is installed but Pango/GObject cannot be loaded.
- ``GET /api/reports/{alert-digest,api-key-inventory,dashboard-audit,
  compliance-posture}?format=json|csv`` — plain data routes for the R4
  registry-only reports, mirroring the legacy ``app.py`` report routes'
  ``{columns, rows, count}`` JSON shape and CSV Content-Disposition. They are
  literal paths registered before the parameterized ``/{report_id}/export``
  route (FastAPI matches in registration order).

Built by a factory so the caller injects its auth dependency (ADR-0183 §3).
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from novafabric.report.generator import PDF_LIBS_HINT
from novafabric.serve.capsule_loader import TooManyCapsulesError
from novafabric.serve.http_cache import conditional_json
from novafabric.serve.report_registry import REPORTS, ReportSpec
from novafabric.serve.reports import (
    csv_headers,
    cut_off_refusal,
    rows_to_csv,
    run_history_truncation,
)
from novafabric.serve.shown_paths import full_paths, shown_record
from novafabric.viz.report_html import render_report_html

_PDF_HINT = (
    "PDF export requires WeasyPrint — install the optional extra: "
    "pip install 'novafabric[compliance]'"
)

#: One PDF is drawn at a time, apart from the capsule jobs, so that a long one does
#: not hold those up.
_PDF_RENDERS = anyio.CapacityLimiter(1)

#: Registry-only reports (R4) that get plain JSON/CSV data routes here; the
#: pre-registry reports keep their legacy routes in ``app.py``.
_DATA_ROUTE_IDS = (
    "alert-digest",
    "api-key-inventory",
    "dashboard-audit",
    "compliance-posture",
)


def _shown_rows(
    report_id: str, rows: list[dict[str, Any]], request: Request
) -> list[dict[str, Any]]:
    """The audit trail's rows name server paths in full to ``admin`` only."""
    if report_id != "dashboard-audit":
        return rows
    return [shown_record(row, full=full_paths(request)) for row in rows]


def _whitelisted_filters(spec: ReportSpec, request: Request) -> dict[str, str]:
    """Filters declared by the spec, validated; 422 on missing required ones.

    Everything else (including the auth token) is ignored — filters are
    echoed into artifacts and must stay a closed set.
    """
    filters = {
        k: request.query_params[k]
        for k in spec.filter_keys
        if request.query_params.get(k)
    }
    missing = [k for k in spec.required_filters if not filters.get(k)]
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"missing required filter(s): {', '.join(missing)}",
        )
    return filters


def build_report_export_router(
    verify_token: Callable[..., Any],
    *,
    capsule_dir: Path,
    db_path: Path | None,
    aggregate_guard: Callable[[str], Any] | None = None,
) -> APIRouter:
    """``aggregate_guard(report_id)`` returns an ADR-0234 refusal verdict (or
    ``None``) for reports whose totals depend on index coverage; a refused
    report is answered 409 with the verdict instead of being rendered into an
    artifact that would carry the numbers without the refusal."""
    router = APIRouter(dependencies=[Depends(verify_token)], tags=["reports"])

    @router.get("/api/reports/catalog")
    async def report_catalog(request: Request) -> Response:
        # Static-ish (changes only on release) — long-ish max_age + 304s.
        return conditional_json(
            request,
            {"reports": [spec.catalog_entry() for spec in REPORTS.values()]},
            max_age=60,
        )

    def _register_data_route(rid: str) -> None:
        spec = REPORTS[rid]

        async def report_data(request: Request, format: str = "json") -> Response:
            if format not in ("json", "csv"):
                raise HTTPException(
                    status_code=422, detail="format must be 'json' or 'csv'"
                )
            filters = _whitelisted_filters(spec, request)
            # Report builders do sync DB/disk work — worker thread (B4).
            columns, rows, notes, cut = await asyncio.to_thread(
                spec.rows_and_notes, capsule_dir, db_path, filters
            )
            rows = _shown_rows(rid, rows, request)
            if format == "csv":
                return Response(
                    content=rows_to_csv(columns, rows),
                    media_type="text/csv",
                    headers=csv_headers(rid, len(rows), cut=cut),
                )
            payload: dict[str, Any] = {"columns": columns, "rows": rows, "count": len(rows)}
            if cut:
                payload["truncated"] = True
            if notes:
                payload["notes"] = notes
            return JSONResponse(payload)

        # Literal paths, registered before /{report_id}/export below.
        router.get(f"/api/reports/{rid}", name=f"report_{rid.replace('-', '_')}")(
            report_data
        )

    for _rid in _DATA_ROUTE_IDS:
        _register_data_route(_rid)

    @router.get("/api/reports/{report_id}/export")
    async def report_export(
        report_id: str,
        request: Request,
        format: str = "html",
    ) -> Response:
        spec = REPORTS.get(report_id)
        if spec is None:
            raise HTTPException(status_code=404, detail=f"unknown report: {report_id}")
        if format not in ("html", "pdf"):
            raise HTTPException(
                status_code=422, detail="format must be 'html' or 'pdf'"
            )
        filters = _whitelisted_filters(spec, request)
        if aggregate_guard is not None:
            verdict = await asyncio.to_thread(aggregate_guard, report_id)
            if verdict is not None:
                return JSONResponse(status_code=409, content={"aggregate": verdict.as_dict()})
        try:
            columns, rows, notes, _ = await asyncio.to_thread(
                spec.rows_and_notes, capsule_dir, db_path, filters
            )
        except TooManyCapsulesError as exc:
            return JSONResponse(
                status_code=409, content={"aggregate": cut_off_refusal(exc).as_dict()}
            )
        rows = _shown_rows(report_id, rows, request)
        if report_id == "run-history":
            over = await asyncio.to_thread(run_history_truncation, capsule_dir, db_path)
            if over:
                notes = [*notes, over.as_dict()["reason"]]
        chart_svg = spec.chart.render(rows, filters) if spec.chart else None
        html = render_report_html(
            title=spec.title,
            columns=columns,
            rows=rows,
            chart_svg=chart_svg,
            chart_title=spec.chart.title if (spec.chart and chart_svg) else None,
            filters=filters,
            generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            notes=notes or None,
        )
        if format == "html":
            return HTMLResponse(
                html,
                headers={
                    "Content-Disposition": (
                        f'attachment; filename="{report_id}.html"'
                    )
                },
            )
        try:
            from weasyprint import HTML  # noqa: PLC0415
        except ImportError as exc:
            raise HTTPException(status_code=501, detail=_PDF_HINT) from exc
        except OSError as exc:
            # WeasyPrint dlopens Pango/GObject while it is imported and raises OSError
            # when they are missing (pip cannot install them). The static hint carries
            # no loader text, so no library path on the server reaches the client.
            raise HTTPException(status_code=501, detail=PDF_LIBS_HINT) from exc
        # Drawing a long table takes seconds: off the event loop, so other requests
        # are still answered, and one at a time.
        pdf_bytes = await anyio.to_thread.run_sync(
            lambda: HTML(string=html).write_pdf(), limiter=_PDF_RENDERS
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{report_id}.pdf"'
            },
        )

    return router
