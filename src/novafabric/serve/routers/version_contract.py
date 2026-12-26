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
  that a flag leaves out (``--topology``, ``--tv5``, ``--console-read``) is reported absent and a
  route that exists is never left off. Nothing here is a hand-written claim
  about what the server "supports".

The capability list is the primary signal (prefer documented capabilities over
string version comparisons); the contract version exists so a breaking change
can be named as one.

The ``identity`` block (contract 1.8, :func:`version_identity`) names the
versions that move independently of the release: the Run Capsule schema the
writers stamp and, when the topology stream is mounted, its wire protocols. It
reports only what the server has from an authoritative constant; anything else
is left out, not guessed. The whole body is described by
``schemas/dashboard-version.schema.json``.

The ``access`` block (contract 1.9, :func:`version_access`) says which mounted
writes the request's own credential does not hold the scope for, so a dashboard
can disable a control with the reason instead of meeting a 403. It is a report:
the authorization dependency decides every request whatever is read here.

Read-only, no request parameters, no filesystem paths, no
secrets — apart from ``access``, the payload is the same for every caller holding ``read``.

Built by a factory so the caller injects its own auth dependency (ADR-0183 §3).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from pydantic.json_schema import SkipJsonSchema

from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric.serve.authz import held_credential, required_scope, satisfies
from novafabric.serve.console_read import OPERATIONS
from novafabric.serve.console_upload import UPLOAD_OPERATIONS
from novafabric.serve.introspect import iter_routes
from novafabric.serve.topology import TDP_STREAM_PATH, TDP_SUBPROTOCOL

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
API_CONTRACT_VERSION: Final[str] = "1.10"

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
    # Mutating actions (contract 1.9). Naming them lets a dashboard disable a
    # control on a server that does not mount it; authorization stays per route.
    "admin_tokens": ("POST", "/api/admin/tokens"),
    "seal_bypass": ("POST", "/api/seal/{capsule_id}/bypass"),
    "erasure": ("POST", "/api/compliance/erasure/request"),
    "registry_write": ("POST", "/api/assets"),
    "policy_actions": ("POST", "/api/policy/check"),
    "cost_analysis": ("POST", "/api/cost/attribute"),
    # Mounted only when `nova serve` is started with a flag:
    "topology": ("GET", "/api/topology/snapshot"),  # --topology
    "topology_live": ("GET", "/api/tv5/windows"),  # --tv5 or --topology
    # --console-read: one capability for each operation
    **{op.capability: ("POST", op.path) for op in OPERATIONS.values()},
    **{op.capability: ("POST", op.path) for op in UPLOAD_OPERATIONS.values()},
}

#: Capabilities that depend on how ``nova serve`` was started rather than on
#: the release. Their absence is configuration, not a version difference.
FLAG_DEPENDENT_CAPABILITIES: Final[frozenset[str]] = frozenset(
    {
        "topology",
        "topology_live",
        *(op.capability for op in OPERATIONS.values()),
        *(op.capability for op in UPLOAD_OPERATIONS.values()),
    }
)


#: The shape of the ``identity`` block. It grows only by optional fields; a change
#: a reader could misread needs a new number.
IDENTITY_FORMAT_VERSION: Final = 1


class VersionArtifactSchemas(BaseModel):
    """The schema version each of the server's writers stamps."""

    run_capsule: str


class VersionTopologyProtocols(BaseModel):
    """The wire protocols of the mounted topology stream."""

    tdp: list[str]
    ads_schema_ids: list[str]


class VersionIdentity(BaseModel):
    """Versions that move independently of the release and of the API contract."""

    format_version: Literal[1]
    artifact_schemas: VersionArtifactSchemas
    #: Absent (never ``null``) when the topology stream is not mounted.
    topology_protocols: VersionTopologyProtocols | SkipJsonSchema[None] = None


class VersionAccess(BaseModel):
    """What the credential of this request may not call. A report, not a decision."""

    held_scope: str
    #: ``"METHOD /path/{template}"`` of each mounted write the held scope does not
    #: cover, mapped to the scope it needs. A route left out is not promised: it
    #: may still refuse (a stricter check on the body, or a route with no scope
    #: in the table).
    refused: dict[str, str]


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
    #: Optional: a server older than contract 1.8 does not send it.
    identity: VersionIdentity | SkipJsonSchema[None] = None
    #: Absent (never ``null``) when no credential was recorded for the request.
    access: VersionAccess | SkipJsonSchema[None] = None


def served_capabilities(app: Any) -> list[str]:
    """Names from :data:`CAPABILITY_ROUTES` whose route is mounted on *app*, sorted."""
    mounted = {(method, info.path) for info in iter_routes(app) for method in info.methods}
    return sorted(name for name, pair in CAPABILITY_ROUTES.items() if pair in mounted)


def version_identity(app: Any) -> dict[str, Any]:
    """The ``identity`` block for *app*: constants only, no I/O and no database."""
    identity: dict[str, Any] = {
        "format_version": IDENTITY_FORMAT_VERSION,
        "artifact_schemas": {"run_capsule": CAPSULE_SCHEMA_VERSION},
    }
    # A WebSocket route, so iter_routes (HTTP only) does not list it.
    if any(getattr(route, "path", None) == TDP_STREAM_PATH for route in app.routes):
        # Imported here: it needs pyarrow, which a mounted stream already loaded.
        from novafabric.serve.topology.ads_encoder import SCHEMA_IDS  # noqa: PLC0415

        identity["topology_protocols"] = {
            "tdp": [TDP_SUBPROTOCOL],
            "ads_schema_ids": sorted(SCHEMA_IDS.values()),
        }
    return identity


#: Methods that only read. Every read a dashboard view makes shows its own refusal.
_READ_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})


def version_access(request: Request) -> dict[str, Any] | None:
    """The ``access`` block for *request*, or ``None`` when nothing was admitted.

    Uses the same table and rule as the authorization dependency, so the two
    cannot disagree about a scope.
    """
    held = held_credential(request)
    if held is None:
        return None
    refused: dict[str, str] = {}
    for info in iter_routes(request.app):
        for method in info.methods - _READ_METHODS:
            required = required_scope(method, info.path)
            if required is not None and not satisfies(held.scope, required):
                refused[f"{method} {info.path}"] = required.value
    return {"held_scope": held.scope.value, "refused": dict(sorted(refused.items()))}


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
        "identity": version_identity(app),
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
        payload = version_payload(
            request.app,
            package_version=package_version(),
            build_sha=build_sha(),
            build_sha_source=build_sha_source() if build_sha_source else "unknown",
        )
        access = version_access(request)
        if access is not None:
            payload["access"] = access
        return payload

    return router
