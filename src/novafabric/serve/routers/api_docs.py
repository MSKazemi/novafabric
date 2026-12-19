"""The API docs page of ``nova serve`` (``/api/docs``) and ``nova server`` (``/docs``).

A short page that points at the OpenAPI document. It runs no script and loads
nothing (FastAPI's built-in Swagger UI and ReDoc load their script from a CDN),
and its own Content-Security-Policy says so.

A router, not an inline route: ``serve/app.py``'s inline-route count is frozen.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from novafabric.serve.csp import NO_SCRIPT_POLICY

# The link is relative: the document sits beside the page, behind any path prefix.
_PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>NovaFabric API</title></head>
<body>
<h1>NovaFabric API</h1>
<p>The API is described by its OpenAPI document:
<a href="openapi.json">openapi.json</a>.</p>
<p>If that link answers 401, fetch the same address with your token:
<code>curl -H "Authorization: Bearer YOUR_TOKEN" ADDRESS</code></p>
<p>This server has no interactive API browser. To browse or try the routes, load
that document into an OpenAPI client you run yourself.</p>
</body>
</html>
"""


def build_api_docs_router(path: str) -> APIRouter:
    """A router with the one docs page at *path*, beside its ``openapi.json``."""
    router = APIRouter()

    @router.get(
        path,
        response_class=HTMLResponse,
        include_in_schema=False,
        operation_id="dashboard_api_docs_page",
        responses={200: {"description": "A static page that links to the OpenAPI document."}},
    )
    async def api_docs_page() -> HTMLResponse:
        """Page without script that links to the OpenAPI document."""
        return HTMLResponse(_PAGE, headers={"Content-Security-Policy": NO_SCRIPT_POLICY})

    return router
