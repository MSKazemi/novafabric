"""Version identity and served capabilities for the dashboard (issues #263, #283).

``GET /api/version`` answers three questions a dashboard needs before it can
explain a version mismatch instead of failing on it:

* **which release is this server** — the installed ``novafabric`` package
  version, and the build's git SHA when one is known (``"unknown"`` otherwise;
  never fabricated);
* **which dashboard API contract does it speak** — :data:`API_CONTRACT_VERSION`,
  a ``MAJOR.MINOR`` string. The dashboard compares it with the contract it was
  built for (``ui/dashboard/src/lib/versionContract.ts``);
* **which capabilities does it actually serve** — derived on every request from
  the routes mounted on the running app (:data:`CAPABILITY_ROUTES`), so a route
  that a flag leaves out (``--topology``, ``--tv5``) is reported absent and a
  route that exists is never left off. Nothing here is a hand-written claim
  about what the server "supports".

The capability list is the primary signal (prefer documented capabilities over
string version comparisons); the contract version exists so a breaking change
can be named as one. Read-only, no request parameters, no filesystem paths, no
secrets — the payload is the same for every caller holding ``read``.

Built by a factory so the caller injects its own auth dependency (ADR-0183 §3).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from novafabric.serve.introspect import iter_routes

#: The dashboard API contract this server speaks, ``MAJOR.MINOR``.
#: MINOR grows when routes, response fields or capabilities are added, and when
#: a refusal moves from a 200 body to a 4xx status (with a changelog migration
#: note); MAJOR grows when a success response changes shape or meaning, or a
#: route, field or capability the dashboard reads is removed.
#: ``scripts/check_api_contract.py`` (CI ``lint``) enforces additions and removals
#: against the previous release tag; it cannot see a change of status or meaning.
#: The dashboard's copy (``DASHBOARD_API_CONTRACT`` in
#: ``ui/dashboard/src/lib/versionContract.ts``) is checked against the value
#: written into ``api/openapi-dashboard.yaml`` (``info.x-nova-api-contract``).
API_CONTRACT_VERSION: Final[str] = "1.5"

#: Capability name -> the ``(METHOD, path template)`` whose presence on the
#: running app means the capability is served. One representative route per
#: capability; names are stable identifiers the dashboard matches on.
CAPABILITY_ROUTES: Final[Mapping[str, tuple[str, str]]] = {
    "runs": ("GET", "/api/runs"),
    "registry": ("GET", "/api/assets"),
    "lineage": ("GET", "/api/lineage/edges"),
    "evidence": ("GET", "/api/evidence"),
    "evidence_cart": ("POST", "/api/evidence/cart/export"),
    "holds": ("GET", "/api/holds"),
    "alerts": ("GET", "/api/alerts/recent"),
    "incidents": ("GET", "/api/incidents"),
    "analytics": ("GET", "/api/analytics/summary"),
    "query": ("POST", "/api/query"),
    "saved_views": ("GET", "/api/views"),
    "dashboards": ("GET", "/api/dashboards"),
    "reports": ("GET", "/api/reports/catalog"),
    "forensics_timeline": ("GET", "/api/runs/{run_id}/forensics-timeline"),
    "trust_surfaces": ("GET", "/api/runs/{run_id}/trust-radar"),
    "replay_workspace": ("GET", "/api/runs/{run_id}/replayability"),
    "backup_status": ("GET", "/api/infra/backups"),
    "doctor_extras": ("GET", "/api/doctor"),
    "knowledge_graph": ("GET", "/v1/kg/status"),
    # Mounted only when `nova serve` is started with a flag:
    "topology": ("GET", "/api/topology/snapshot"),  # --topology
    "topology_live": ("GET", "/api/tv5/windows"),  # --tv5 or --topology
}

#: Capabilities that depend on how ``nova serve`` was started rather than on
#: the release. Their absence is configuration, not a version difference.
FLAG_DEPENDENT_CAPABILITIES: Final[frozenset[str]] = frozenset({"topology", "topology_live"})


class VersionContractResponse(BaseModel):
    """``GET /api/version`` — what this server is and what it serves."""

    service: str
    version: str
    build_sha: str
    #: How far to trust ``build_sha``: ``stamp`` (a release build, or ``NOVA_BUILD_SHA``),
    #: ``git`` (a source checkout; not a release build) or ``unknown``. Additive.
    build_sha_source: Literal["stamp", "git", "unknown"] = "unknown"
    api_contract: str
    capabilities: list[str]
    flag_dependent: list[str]


def served_capabilities(app: Any) -> list[str]:
    """Names from :data:`CAPABILITY_ROUTES` whose route is mounted on *app*, sorted."""
    mounted = {(method, info.path) for info in iter_routes(app) for method in info.methods}
    return sorted(name for name, pair in CAPABILITY_ROUTES.items() if pair in mounted)


def version_payload(
    app: Any, *, package_version: str, build_sha: str, build_sha_source: str = "unknown"
) -> dict[str, Any]:
    """The ``/api/version`` body for *app* (pure apart from walking its routes)."""
    return {
        "service": "nova-serve",
        "version": package_version,
        "build_sha": build_sha,
        "build_sha_source": build_sha_source,
        "api_contract": API_CONTRACT_VERSION,
        "capabilities": served_capabilities(app),
        "flag_dependent": sorted(FLAG_DEPENDENT_CAPABILITIES),
    }


def build_version_contract_router(
    verify_token: Callable[..., Any],
    *,
    package_version: Callable[[], str],
    build_sha: Callable[[], str],
    build_sha_source: Callable[[], str] | None = None,
) -> APIRouter:
    """Router for ``GET /api/version``.

    *package_version* and *build_sha* are injected so this module does not
    import ``serve.app`` (which imports this one).
    """
    router = APIRouter(dependencies=[Depends(verify_token)], tags=["meta"])

    @router.get(
        "/api/version",
        operation_id="dashboardGetVersion",
        responses={200: {"model": VersionContractResponse}},
        response_model=None,
    )
    # A plain ``def``: the first build-SHA lookup may run `git` once (cached
    # afterwards), so FastAPI runs this in the threadpool, off the event loop.
    def get_version(request: Request) -> dict[str, Any]:
        """Server version, dashboard API contract and the capabilities it serves."""
        return version_payload(
            request.app,
            package_version=package_version(),
            build_sha=build_sha(),
            build_sha_source=build_sha_source() if build_sha_source else "unknown",
        )

    return router
