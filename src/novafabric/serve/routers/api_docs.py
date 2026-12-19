"""``GET /api/docs``: a short page that points at the OpenAPI document.

The page is served from the dashboard's origin, so it runs no script and loads
nothing (FastAPI's built-in Swagger UI loads its script from a CDN). Its own
Content-Security-Policy says so.

A router, not an inline route: ``serve/app.py``'s inline-route count is frozen.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from novafabric.serve.csp import NO_SCRIPT_POLICY

_PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>NovaFabric local API</title></head>
<body>
<h1>NovaFabric local API (experimental)</h1>
<p>The API is described by its OpenAPI document:
<a href="/api/openapi.json">/api/openapi.json</a>.</p>
<p>This server has no interactive API browser. To browse or try the routes, load
that document into an OpenAPI tool you run yourself. The route table is also in
<code>docs/api-reference.md</code>.</p>
</body>
</html>
"""


def build_api_docs_router() -> APIRouter:
    """The router with the one public ``/api/docs`` page."""
    router = APIRouter()

    @router.get("/api/docs", response_class=HTMLResponse, include_in_schema=False)
    async def api_docs_page() -> HTMLResponse:
        """Page without script that links to the OpenAPI document."""
        return HTMLResponse(_PAGE, headers={"Content-Security-Policy": NO_SCRIPT_POLICY})

    return router
