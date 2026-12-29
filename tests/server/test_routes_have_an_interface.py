"""Every ``nova server`` and ``nova serve`` route has a CLI command, an SDK method or a reason.

A new route fails here until it gets one entry below:

* ``CLI``: a ``nova`` command that does the same operation. It may work on the
  server's own registry or capsule directory instead of calling the route. That the
  command does the same operation is a reviewed claim; only its existence is checked.
* ``PYTHON_SDK`` / ``TYPESCRIPT_SDK``: a client method that sends this request.
* ``ALLOWED``: neither exists, with the reason.

The two apps have their own tables, because they share paths such as ``/livez``:
``SERVE_CLI`` and ``SERVE_ALLOWED`` are for the dashboard server, ``nova serve``. No
SDK method calls one of its routes.

``nova server`` routes are those ``create_app`` mounts with the default settings and
with every on/off setting turned on.
``test_a_route_behind_a_setting_outside_the_routes_package_is_listed`` names what that
does not reach. ``test_a_route_nova_serve_adds_is_listed`` does the same for ``nova serve``.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import re
import socket
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("uvicorn")

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import APIRouter, FastAPI  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from starlette.routing import Route, Router, WebSocketRoute  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

import novafabric.cli.serve as cli_serve  # noqa: E402
import novafabric.server.app as server_app  # noqa: E402
from novafabric._route_params import plain_template  # noqa: E402
from novafabric.cli.introspect import command_paths  # noqa: E402
from novafabric.cli.main import app as nova_cli  # noqa: E402
from novafabric.client import NovaFabricAPIError, NovaFabricClient  # noqa: E402
from novafabric.serve.app import create_app as create_serve_app  # noqa: E402
from novafabric.server import routes as route_package  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.observability import install_server_observability  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
TYPESCRIPT_CLIENT = REPO_ROOT / "packages/nova-sdk-ts/src/client.ts"

CLI: dict[str, str] = {
    "POST /v0/auth/device/code": "nova login",
    "POST /v0/auth/token": "nova login",
    "GET /v0/auth/saml/metadata": "nova server saml-metadata",
    "GET /.well-known/mcp.json": "nova mcp card validate",
    "POST /v0/admin/flush-jwks": "nova server flush-jwks-cache",
    "POST /v0/admin/offline-tokens/{token_id}/revoke": "nova server revoke-token",
    "POST /v0/admin/roles": "nova server assign-role",
    "DELETE /v0/admin/roles/{subject}/{role}": "nova server revoke-role",
    "GET /v0/workspaces": "nova server workspace list",
    "GET /v0/workspaces/{ws_id}": "nova server workspace show",
    "GET /v0/service-accounts": "nova server service-account list",
    "GET /v0/webhooks": "nova server webhook list",
    "GET /v0/webhooks/{hook_id}/deliveries": "nova server webhook deliveries",
    "GET /v0/api-keys": "nova server api-key list",
    "POST /v0/api-keys": "nova server api-key create",
    "DELETE /v0/api-keys/{key_id}": "nova server api-key revoke",
    "POST /v0/api-keys/{key_id}/rotate": "nova server api-key rotate",
    "GET /v0/assets": "nova list",
    "POST /v0/assets": "nova register",
    "GET /v0/assets/{asset_id}": "nova inspect",
    "PUT /v0/assets/{asset_id}/promote": "nova promote direct",
    "DELETE /v0/capsules/{run_id}": "nova capsule delete",
    "POST /v0/capsules/{run_id}/scores": "nova score submit",
    "GET /v0/lineage/nodes": "nova lineage export-graph",
    "GET /v0/lineage/blast-radius": "nova lineage blast-radius",
    "GET /v0/lineage/provenance": "nova lineage provenance",
    "GET /v0/lineage/replay-chain": "nova lineage replay-chain",
    "POST /v0/replays": "nova replay",
    "POST /v0/evidence": "nova export-evidence",
    "POST /v0/seal/{capsule_id}/verify": "nova seal verify",
    "GET /v0/runs/suggest-register": "nova suggest-register",
    "GET /v0/usage/export": "nova server usage export",
}

PYTHON_SDK: dict[str, tuple[str, Callable[[NovaFabricClient], object]]] = {
    "GET /health": ("health", lambda c: c.health()),
    "GET /v0/capsules": ("list_capsules", lambda c: c.list_capsules()),
    "POST /v0/capsules": ("upload_capsule", lambda c: c.upload_capsule(b"zip")),
    "GET /v0/capsules/{run_id}": ("get_capsule", lambda c: c.get_capsule("r1")),
    "POST /v0/capsules/{run_id}/scores": ("submit_score", lambda c: c.submit_score("r1", {})),
    "GET /v0/assets": ("list_assets", lambda c: c.list_assets()),
    "GET /v0/assets/{asset_id}": ("get_asset", lambda c: c.get_asset("a1")),
}

TYPESCRIPT_SDK: dict[str, str] = {
    "POST /v0/evidence": "exportEvidence",
    "GET /v0/evidence/{bundle_id}": "getEvidenceBundle",
    "GET /v0/evidence/{bundle_id}/download": "downloadEvidenceBundle",
}

_ORGS = "No command or SDK method yet: organizations are managed, and workspaces changed, over HTTP only."
_ACCOUNTS = "No command or SDK method yet: service accounts are changed over HTTP only."
_WEBHOOKS = "No command or SDK method yet: `nova server webhook` only lists webhooks and deliveries."
_REPLAYS = "No command or SDK method yet: `nova jobs` reads the local job store, not the server's."
_SCIM = "SCIM 2.0 protocol (RFC 7644): the identity provider is the client."
_SAML = "SAML protocol: the browser and the identity provider are the clients."
_PROBE = "Read by probes and monitoring, not by an operator's command."
_API_DOCS = "The API's own description, read by a browser or a client generator."
_SEAL_POLICY = (
    "No command or SDK method shows the policy's content: "
    "`nova policy list` shows version, namespace and date only."
)

ALLOWED: dict[str, str] = {
    "GET /v0/orgs": _ORGS,
    "POST /v0/orgs": _ORGS,
    "GET /v0/orgs/{org_id}": _ORGS,
    "DELETE /v0/orgs/{org_id}": _ORGS,
    "POST /v0/workspaces": _ORGS,
    "DELETE /v0/workspaces/{ws_id}": _ORGS,
    "POST /v0/workspaces/{ws_id}/memberships": _ORGS,
    "DELETE /v0/workspaces/{ws_id}/memberships/{principal}/{role}": _ORGS,
    "POST /v0/service-accounts": _ACCOUNTS,
    "POST /v0/service-accounts/{account_id}/disable": _ACCOUNTS,
    "POST /v0/webhooks": _WEBHOOKS,
    "GET /v0/webhooks/{hook_id}": _WEBHOOKS,
    "PATCH /v0/webhooks/{hook_id}": _WEBHOOKS,
    "DELETE /v0/webhooks/{hook_id}": _WEBHOOKS,
    "POST /v0/webhooks/{hook_id}/ping": _WEBHOOKS,
    "POST /v0/webhooks/{hook_id}/deliveries/{delivery_id}/redeliver": _WEBHOOKS,
    "GET /v0/admin/roles": "No command or SDK method yet: roles can be assigned but not listed.",
    "POST /v0/capsules/bulk-delete": (
        "No command or SDK method yet: `nova capsule delete` removes one capsule."
    ),
    "GET /v0/replays/{replay_id}": _REPLAYS,
    "DELETE /v0/replays/{replay_id}": _REPLAYS,
    "GET /v0/replays/{replay_id}/events": _REPLAYS,
    "GET /v0/seal/policy": _SEAL_POLICY,
    "GET /v0/seal/{capsule_id}/proposals": (
        "No command or SDK method yet: nothing lists a capsule's proposals."
    ),
    "GET /v0/usage": (
        "No command or SDK method yet: `nova server usage export` gives a different report."
    ),
    "GET /v0/version": "No command or SDK method yet: `nova --version` is the local install.",
    "POST /v0/auth/approve": "Demo device grant: the approval step, not part of `nova login`.",
    "GET /v0/auth/saml/login": _SAML,
    "POST /v0/auth/saml/acs": _SAML,
    "GET /scim/v2/ServiceProviderConfig": _SCIM,
    "GET /scim/v2/ResourceTypes": _SCIM,
    "GET /scim/v2/Schemas": _SCIM,
    "GET /scim/v2/Users": _SCIM,
    "POST /scim/v2/Users": _SCIM,
    "GET /scim/v2/Users/{user_id}": _SCIM,
    "PATCH /scim/v2/Users/{user_id}": _SCIM,
    "PUT /scim/v2/Users/{user_id}": _SCIM,
    "DELETE /scim/v2/Users/{user_id}": _SCIM,
    "GET /scim/v2/Groups": _SCIM,
    "POST /scim/v2/Groups": _SCIM,
    "GET /scim/v2/Groups/{group_id}": _SCIM,
    "PATCH /scim/v2/Groups/{group_id}": _SCIM,
    "PUT /scim/v2/Groups/{group_id}": _SCIM,
    "DELETE /scim/v2/Groups/{group_id}": _SCIM,
    "GET /livez": _PROBE,
    "GET /readyz": _PROBE,
    "GET /metrics": _PROBE,
    "GET /docs": _API_DOCS,
    "GET /openapi.json": _API_DOCS,
}


SERVE_CLI: dict[str, str] = {
    # assets, evals and reports
    "GET /api/assets": "nova list",
    "POST /api/assets": "nova register",
    "POST /api/assets/register-from-yaml": "nova register",
    "GET /api/assets/{asset_id}": "nova inspect",
    "GET /api/assets/{name}/{version}": "nova inspect",
    "GET /api/assets/{name}/diff": "nova asset diff",
    "DELETE /api/assets/{name}/{version}": "nova unregister",
    "POST /api/assets/{asset_id}/eval": "nova eval agent",
    "POST /api/assets/{name}/{version}/eval": "nova eval agent",
    "POST /api/assets/{asset_id}/promote": "nova promote direct",
    "POST /api/assets/{name}/{version}/promote": "nova promote direct",
    "POST /api/assets/{name}/rollback": "nova rollback",
    "POST /api/assets/{asset_id}/approve": "nova approve",
    "POST /api/validate-spec": "nova validate",
    "GET /api/report": "nova report",
    "POST /api/eval/compare": "nova eval compare",
    "GET /api/eval/suites": "nova eval list",
    "POST /api/eval/run": "nova eval run",
    # runs
    "GET /api/runs/suggest-register": "nova suggest-register",
    "GET /api/runs/cost-summary": "nova cost report",
    "GET /api/runs/{run_id}": "nova run show",
    "GET /api/runs/{run_id}/children": "nova run show",
    "GET /api/runs/{run_id}/tree": "nova run show",
    "DELETE /api/runs/{run_id}": "nova capsule delete",
    "GET /api/runs/{run_id}/energy": "nova energy report",
    "GET /api/runs/{run_id}/ledger": "nova ledger verify",
    "GET /api/runs/{run_id}/safety-case": "nova safety-case build",
    "POST /api/runs/{run_id}/verify": "nova verify",
    "POST /api/runs/{run_id}/validate": "nova validate",
    "POST /api/runs/{run_id}/validate-distributed": "nova run validate-distributed",
    "GET /api/runs/{run_id}/run-lineage": "nova run lineage",
    "POST /api/runs/{run_id}/replay/forensic": "nova replay",
    "POST /api/runs/{run_id}/replay/dry-run": "nova replay",
    "POST /api/runs/{run_id}/replay/semantic": "nova replay",
    "POST /api/runs/{run_id}/replay/exact": "nova replay",
    "POST /api/runs/{run_id}/redact": "nova redact",
    "GET /api/runs/{run_id}/redaction-proof": "nova scan-secrets",
    "GET /api/runs/{run_id}/scan-secrets": "nova scan-secrets",
    "GET /api/runs/{run_id}/redaction-xray": "nova redaction-xray",
    "POST /api/runs/{run_id}/scores": "nova score submit",
    "GET /api/runs/{run_id}/forensics-timeline": "nova forensics timeline",
    "GET /api/runs/{run_id}/trust-radar": "nova trust-radar",
    "GET /api/runs/{run_id}/diagnose": "nova diagnose",
    "POST /api/runs/{run_id}/export-system-card": "nova export-system-card",
    "GET /api/assure/{run_id}": "nova assure",
    # evidence, seals and lineage
    "POST /api/evidence/{run_id}": "nova export-evidence",
    "POST /api/evidence/{run_id}/bind": "nova evidence bind",
    "GET /api/evidence/completeness/{run_id}": "nova evidence completeness",
    "POST /api/evidence/{bundle_id}/verify": "nova verify",
    "POST /api/evidence/cart/export": "nova evidence export-selection",
    "POST /api/seal/sigstore/sign": "nova seal sign",
    "POST /api/seal/sigstore/verify": "nova verify",
    "POST /api/seal/{capsule_id}/verify": "nova seal verify",
    "POST /api/seal/{capsule_id}/bypass": "nova seal bypass",
    "GET /api/seal/log/verify": "nova seal log verify",
    "GET /api/seal/ratchet/status": "nova seal ratchet status",
    "POST /api/seal/ratchet/init": "nova seal ratchet init",
    "POST /api/seal/ratchet/rotate": "nova seal ratchet rotate",
    "GET /api/lineage/provenance/{ref:path}": "nova lineage provenance",
    "GET /api/lineage/blast-radius/{ref:path}": "nova lineage blast-radius",
    "GET /api/lineage/replay-chain/{run_id}": "nova lineage replay-chain",
    "GET /api/lineage/time-travel/{ref:path}": "nova lineage time-travel",
    "GET /api/lineage/edges": "nova lineage export-graph",
    "POST /api/lineage/import": "nova lineage import",
    "GET /api/lineage/{run_id}/emit-openlineage": "nova lineage emit-openlineage",
    "POST /api/lineage/export-prov": "nova lineage export-prov",
    "GET /api/lineage-store/profile": "nova lineage-store profile",
    # views, holds, audit and cost
    "GET /api/diff": "nova diff",
    "GET /api/audit": "nova audit-log tail",
    "GET /api/holds": "nova hold list",
    "POST /api/holds": "nova hold create",
    "POST /api/holds/{hold_id}/release": "nova hold release",
    "POST /api/query": "nova query",
    "GET /api/dashboards": "nova dashboard list",
    "GET /api/dashboards/{dashboard_id}": "nova dashboard show",
    "GET /api/dashboards/{dashboard_id}/export": "nova dashboard export",
    "GET /api/dashboard-widgets/{widget_id}/export": "nova dashboard export",
    "POST /api/dashboards/validate": "nova dashboard validate",
    "POST /api/dashboards/apply": "nova dashboard apply",
    "GET /api/views": "nova view list",
    "POST /api/views": "nova view save",
    "DELETE /api/views/{view_id}": "nova view rm",
    "POST /api/cost/attribute": "nova cost attribute",
    "POST /api/cost/fairness": "nova cost fairness",
    "POST /api/cost/usage-breakdown": "nova cost usage-breakdown",
    "GET /api/cost/pricing": "nova pricing list",
    "GET /api/cost/report": "nova cost report",
    # the console's read operations (--console-read)
    "POST /api/console/read/a2a-card-verify": "nova a2a-card verify",
    "POST /api/console/read/assure-alarm-check": "nova assure-alarm check",
    "POST /api/console/read/assure-impact-report": "nova assure-impact report",
    "POST /api/console/read/assure-run-check": "nova assure-run check",
    "POST /api/console/read/passport-verify": "nova passport verify",
    "POST /api/console/read/energy-verify": "nova energy verify",
    "POST /api/console/read/kg-audit": "nova kg audit",
    "POST /api/console/read/kg-query": "nova kg query",
    "POST /api/console/read/ledger-verify": "nova ledger verify",
    "POST /api/console/read/mcp-card-validate": "nova mcp card validate",
    "POST /api/console/read/eval-dataset-version-verify": "nova eval dataset-version verify",
    "POST /api/console/read/replay-equivalence-check": "nova replay-equivalence check",
    "POST /api/console/read/insurance-sla-verify": "nova insurance sla verify",
    "POST /api/console/read/insurance-coverage-check": "nova insurance coverage check",
    "POST /api/console/read/assure-baseline-verify": "nova assure-baseline verify",
    "POST /api/console/read/eval-suite-chain-verify": "nova eval suite-chain verify",
    "POST /api/console/read/safety-case-verify": "nova safety-case verify",
    "POST /api/console/read/evidence-runai-verify": "nova evidence runai verify",
    "POST /api/console/read/annotate-queue-list": "nova annotate queue list",
    "POST /api/console/read/eval-score-config-list": "nova eval score config list",
    "POST /api/console/read/label-get": "nova label get",
    "POST /api/console/read/label-history": "nova label history",
    "POST /api/console/read/label-list": "nova label list",
    "POST /api/console/read/label-status": "nova label status",
    "POST /api/console/read/pricing-show": "nova pricing show",
    "POST /api/console/read/prompt-diff": "nova prompt diff",
    "POST /api/console/read/prompt-get": "nova prompt get",
    "POST /api/console/read/prompt-history": "nova prompt history",
    "POST /api/console/read/session-list": "nova session list",
    "POST /api/console/read/view-list": "nova view list",
    "POST /api/console/read/consent-verify": "nova consent verify",
    "POST /api/console/read/hitl-context-verify": "nova hitl context verify",
    "POST /api/console/read/model-chain-verify": "nova model chain verify",
    "POST /api/console/read/embodied-trajectory-verify": "nova embodied trajectory verify",
    "POST /api/console/read/science-lab-verify": "nova science lab verify",
    "POST /api/console/read/science-receipt-verify": "nova science receipt verify",
    "POST /api/console/read/science-instrument-show": "nova science instrument show",
    "POST /api/console/read/science-lab-show": "nova science lab show",
    "POST /api/console/read/embodied-odd-show": "nova embodied odd show",
    "POST /api/console/read/embodied-sim2real-show": "nova embodied sim2real show",
    "POST /api/console/read/embodied-sim2real-verify": "nova embodied sim2real verify",
    "POST /api/console/read/embodied-teleop-list": "nova embodied teleop list",
    "POST /api/console/read/embodied-timing-show": "nova embodied timing show",
    "POST /api/console/read/safety-control-show": "nova safety control show",
    "POST /api/console/read/safety-signal-list": "nova safety signal list",
    "POST /api/console/read/safety-tripwire-list": "nova safety tripwire list",
    "POST /api/console/read/search": "nova search",
    "POST /api/console/read/session-show": "nova session show",
    "POST /api/console/read/view-show": "nova view show",
    "POST /api/console/read/trend": "nova trend",
    "POST /api/console/read/mcp-card-show": "nova mcp card show",
    "POST /api/console/read/annotate-queue-show": "nova annotate queue show",
    "POST /api/console/read/comment-list": "nova comment list",
    "POST /api/console/read/eval-score-list": "nova eval score list",
    "POST /api/console/read/experiment-list": "nova experiment list",
    "POST /api/console/read/experiment-show": "nova experiment show",
    "POST /api/console/read/experiment-compare": "nova experiment compare",
    "POST /api/console/read/jobs-list": "nova jobs list",
    "POST /api/console/read/jobs-status": "nova jobs status",
    "POST /api/console/read/preservation-reseal-verify": "nova preservation reseal verify",
    "POST /api/console/read/preservation-ltv-verify": "nova preservation ltv verify",
    "POST /api/console/read/trust-path-verify": "nova trust-path verify",
    "POST /api/console/read/ledger-status": "nova ledger status",
    "POST /api/console/read/pii-status": "nova pii status",
    "POST /api/console/read/retention-status": "nova retention status",
    "POST /api/console/read/retention-plan": "nova retention plan",
    "POST /api/console/read/retention-explain": "nova retention explain",
    "POST /api/console/read/capture-ui-show": "nova capture-ui show",
    "POST /api/console/read/capture-ui-verify": "nova capture-ui verify",
    "POST /api/console/read/media-list": "nova media list",
    "POST /api/console/read/provenance-show": "nova provenance show",
    "POST /api/console/read/provenance-verify": "nova provenance verify",
    "POST /api/console/read/provenance-watermark-show": "nova provenance watermark show",
    "POST /api/console/read/memory-trace": "nova memory trace",
    "POST /api/console/read/aibom-validate": "nova aibom validate",
    "POST /api/console/read/eval-card-show": "nova eval card show",
    "POST /api/console/read/eval-card-verify": "nova eval card verify",
    "POST /api/console/read/eval-score-config-get": "nova eval score config get",
    "POST /api/console/read/eval-score-config-show": "nova eval score config show",
    "POST /api/console/read/prompt-list": "nova prompt list",
    "POST /api/console/read/insights": "nova insights",
    # administration and operations
    "POST /api/admin/reindex-runs": "nova ingest-capsule",
    "POST /api/ingest-capsule": "nova ingest-capsule",
    "GET /api/admin/api-keys": "nova server api-key list",
    "POST /api/admin/roles": "nova server assign-role",
    "DELETE /api/admin/roles/{subject}/{role}": "nova server revoke-role",
    "GET /api/admin/new-run-id": "nova new-run-id",
    "POST /api/admin/flush-jwks-cache": "nova server flush-jwks-cache",
    "POST /api/admin/rebuild-metadata-db": "nova rebuild-metadata-db",
    "GET /api/doctor": "nova doctor",
    "POST /api/db/upgrade": "nova db upgrade",
    "POST /api/capsule-migrate": "nova migrate",
    "GET /api/ops/daemon-status": "nova daemon status",
    "GET /api/storage/validate": "nova storage validate",
    "GET /api/storage/inspect/{run_id}": "nova storage inspect",
    "GET /api/schema/list": "nova schema list",
    # compliance, policy and incidents
    "GET /api/compliance/annex-iv": "nova export-annex-iv",
    "GET /api/compliance/nis2": "nova export-nis2",
    "GET /api/compliance/subject-proof": "nova subject-proof",
    "GET /api/compliance/audit/map": "nova audit map",
    "POST /api/compliance/audit/report": "nova audit report",
    "GET /api/compliance/audit/coverage": "nova audit coverage",
    "POST /api/compliance/audit/bundle": "nova audit bundle",
    "POST /api/compliance/audit/verify": "nova audit verify",
    "POST /api/compliance/erasure/request": "nova pii erase",
    "GET /api/compliance/erasure/status": "nova pii erasure-queue list",
    "POST /api/compliance/pii/erase": "nova pii erase",
    "GET /api/compliance/euaiact/status": "nova euaiact status",
    "POST /api/compliance/euaiact/export": "nova euaiact export",
    "POST /api/compliance/export/rocrate": "nova export-rocrate",
    "POST /api/compliance/export/c2pa": "nova export-c2pa",
    "POST /api/compliance/export/ropa": "nova export-ropa",
    "POST /api/compliance/export/aibom": "nova export-aibom",
    "POST /api/compliance/export/nist-rmf": "nova export-nist-rmf",
    "POST /api/compliance/export/hipaa-proof": "nova export-hipaa-proof",
    # One route for many kinds and formats, each with its own command; one is named.
    "POST /api/compliance/export/{kind}": "nova export-foia",
    "POST /api/compliance/examiner/{format}": "nova export-examiner bagit",
    "GET /api/governance/classify": "nova classify from-capsule",
    "GET /api/governance/vocabularies": "nova classify list-vocabularies",
    "POST /api/governance/classify-manual": "nova classify run",
    "GET /api/aibom/status": "nova aibom status",
    "POST /api/aibom/generate": "nova aibom generate",
    "GET /api/policy/capture-level": "nova policy capture-level get",
    "POST /api/policy/capture-level": "nova policy capture-level set",
    "POST /api/policy/test": "nova policy test",
    "GET /api/policy/explain": "nova policy explain",
    "GET /api/policy/list": "nova policy list",
    "POST /api/policy/sign": "nova policy sign",
    "POST /api/mcp/scan": "nova mcp scan",
    "POST /api/mcp/risk-report": "nova mcp risk-report",
    "GET /api/incidents": "nova incident list",
    "POST /api/incidents": "nova incident open",
    "GET /api/incidents/{incident_id}": "nova incident status",
    "GET /api/incidents/{incident_id}/export": "nova incident export",
    # knowledge graph
    "GET /api/kg/status": "nova kg status",
    "GET /v1/kg/status": "nova kg status",
    "GET /api/kg/agents/{agent_id}/edges": "nova kg query",
    "GET /v1/kg/query": "nova kg query",
    "GET /v1/kg/audit": "nova kg audit",
    "POST /api/kg/init": "nova kg init",
    "POST /api/kg/ingest": "nova kg ingest",
    "POST /api/kg/ingest-all": "nova kg ingest",
    "POST /api/kg/detect": "nova kg detect",
    "POST /api/kg/attack-path": "nova kg attack-path",
    "POST /api/kg/blast-radius": "nova kg blast-radius",
    "GET /api/kg/aliases": "nova kg alias list",
    "POST /api/kg/aliases": "nova kg alias register",
    "GET /api/kg/entity-queue": "nova kg entity-queue list",
    "GET /api/kg/entity-queue/stats": "nova kg entity-queue stats",
    "POST /api/kg/entity-queue/{item_id}/approve": "nova kg entity-queue approve",
    "POST /api/kg/entity-queue/{item_id}/reject": "nova kg entity-queue reject",
}

_SIGN_IN = "The browser's own sign-in and tickets, not an operator's task."
_REPORT = "No command builds this dashboard report; `nova report` is the asset inventory only."
_TOPOLOGY = "Feeds the live topology view; no command shows it."
_OTLP = "OTLP/HTTP ingest: the exporter in the traced program is the client."

SERVE_ALLOWED: dict[str, str] = {
    "ASGI /": "The dashboard's static files.",
    "GET /": "Placeholder page served when the dashboard's files are missing.",
    "WS /{ws_path:path}": "Closes a WebSocket that matches no other route.",
    "GET /api/health": _PROBE,
    "GET /livez": _PROBE,
    "GET /readyz": _PROBE,
    "GET /metrics": _PROBE,
    "GET /api/docs": _API_DOCS,
    "GET /api/openapi.json": _API_DOCS,
    "GET /api/version": "The dashboard's API contract and capabilities, read by the dashboard.",
    "POST /api/stream-ticket": _SIGN_IN,
    "POST /api/session": _SIGN_IN,
    "DELETE /api/session": _SIGN_IN,
    "POST /api/evidence/{bundle_id}/download-ticket": _SIGN_IN,
    "POST /api/otlp/v1/traces": _OTLP,
    "POST /api/otlp/v1/logs": _OTLP,
    "GET /api/stats": "No command gives the dashboard's home-page counts.",
    "GET /api/runs": "No command lists runs.",
    "GET /api/runs/search": (
        "No command lists runs: `nova search` only matches text, as this route's "
        "content scope does."
    ),
    "GET /api/runs/stream": "No command follows new runs as they arrive.",
    "GET /api/runs/{run_id}/file/{filepath:path}": (
        "No command prints a capsule's file; the capsule is a directory on disk."
    ),
    "GET /api/runs/{run_id}/replayability": (
        "No command gives this view: `nova replay --dry-run` reports what would execute, "
        "not the capsule's replayability.json or the replays already recorded."
    ),
    "GET /api/runs/{run_id}/tool-permission-events": (
        "No command reads the tool-permission events."
    ),
    "GET /api/assets/{asset_id}/eval-history": "No command lists an asset's eval results.",
    "GET /api/assets/{asset_id}/approvals": (
        "No command lists approvals: `nova approve` only records one."
    ),
    "GET /api/evidence": "No command lists Evidence Bundles.",
    "GET /api/evidence/{bundle_id}": (
        "No command prints the manifest and attestation: `nova verify` gives the verdict."
    ),
    "GET /api/evidence/{bundle_id}/download": (
        "The browser's download of a file that is already in the local evidence folder."
    ),
    "POST /api/evidence/cart/preview": (
        "No command previews what an export would sign before it writes it."
    ),
    "GET /api/analytics/summary": (
        "No command gives this summary: `nova query` and `nova trend` compute their own."
    ),
    "GET /api/alerts/recent": (
        "No command lists alert deliveries: `nova events tail` reads the event log only."
    ),
    "GET /api/filter/parse": "The filter bar's own parsing of what is typed.",
    "GET /api/filter/suggest": "The filter bar's own suggestions while typing.",
    "GET /api/filter/runs": "No command lists the matching runs: `nova query` only aggregates.",
    "GET /api/dashboard-widgets/{widget_id}/data": "No command runs a widget's query.",
    "GET /api/infra/backups": "No command lists backup sets: `nova backup verify` checks one.",
    "GET /api/infra/collector": "No command reads the collector's health file.",
    "GET /api/storage/stats": "No command shows the object store's statistics.",
    "GET /api/storage/manifest-chain": "No command shows the manifest chain's entries.",
    "GET /api/adapters": "No command lists the framework adapters.",
    "GET /api/admin/roles": "No command lists role assignments.",
    "GET /api/admin/tokens": "No command lists the dashboard's local tokens.",
    "POST /api/admin/tokens": (
        "No command issues a named local token: `nova serve --new-link` issues one for a "
        "link only, and `nova server issue-token` signs a `nova server` token."
    ),
    "DELETE /api/admin/tokens/{fingerprint}": (
        "No command revokes a local token by fingerprint: `nova server revoke-token` "
        "revokes `nova server` tokens, which are a different store."
    ),
    "POST /api/policy/check": (
        "No command evaluates one policy input: `nova policy test` runs the bundle's tests."
    ),
    "GET /api/policy/recent-decisions": "No command lists decision IDs.",
    "GET /api/seal/policy": _SEAL_POLICY,
    "GET /api/seal/{capsule_id}/proposals": "No command lists a capsule's proposals.",
    "GET /api/kg/topology": "No command exports the knowledge graph's nodes and edges.",
    "POST /api/incidents/{incident_id}/transition": (
        "No command closes an incident: `nova incident export` only marks an open one "
        "reported."
    ),
    "GET /api/compliance/export/kinds": "No command lists the export kinds the panel offers.",
    "GET /api/reports/catalog": _REPORT,
    "GET /api/reports/alert-digest": _REPORT,
    "GET /api/reports/api-key-inventory": _REPORT,
    "GET /api/reports/dashboard-audit": _REPORT,
    "GET /api/reports/compliance-posture": _REPORT,
    "GET /api/reports/run-history": _REPORT,
    "GET /api/reports/cost-burn": _REPORT,
    "GET /api/reports/throughput": _REPORT,
    "GET /api/reports/executive-summary": _REPORT,
    "GET /api/reports/evidence-inventory": _REPORT,
    "GET /api/reports/eval-regression": _REPORT,
    "GET /api/reports/policy-audit": _REPORT,
    "GET /api/reports/seal-verification": _REPORT,
    "GET /api/reports/capsule-compare": _REPORT,
    "GET /api/reports/release-comparison": _REPORT,
    "GET /api/reports/{report_id}/export": _REPORT,
    "GET /topology/clusters": _TOPOLOGY,
    "GET /topology/cluster-edges": _TOPOLOGY,
    "GET /topology/cluster-list": _TOPOLOGY,
    "WS /topology/stream": _TOPOLOGY,
    "GET /metrics/stream": _TOPOLOGY,
    "POST /api/topology/seed": _TOPOLOGY,
    "POST /api/topology/credential": _TOPOLOGY,
    "GET /api/topology/snapshot": _TOPOLOGY,
    "GET /api/tv5/live": _TOPOLOGY,
    "GET /api/tv5/windows": _TOPOLOGY,
    "GET /api/tv5/snapshot/{window_id}": _TOPOLOGY,
    "WS /api/tv5/ws": _TOPOLOGY,
}


def _every_setting_on(settings: BaseModel) -> BaseModel:
    """A copy with each on/off setting on. Not validated: nothing here is served."""
    on: dict[str, Any] = {}
    for name in type(settings).model_fields:
        value = getattr(settings, name)
        if isinstance(value, bool):
            on[name] = True
        elif isinstance(value, BaseModel):
            on[name] = _every_setting_on(value)
    return settings.model_copy(update=on)


def _app() -> FastAPI:
    """The server with every setting-gated router mounted."""
    config = _every_setting_on(ServerConfig())
    assert isinstance(config, ServerConfig)
    return create_app(config)


def _walk(routes: list[Any], prefix: str = "") -> Iterator[str]:
    """Each entry of a route tree. What has no route table is listed as ``ASGI``."""
    for route in routes:
        path = plain_template(prefix + getattr(route, "path", ""))
        if hasattr(route, "original_router"):  # FastAPI >= 0.141: a lazy include
            included = getattr(route.include_context, "prefix", "") or ""
            yield from _walk(route.original_router.routes, prefix + included)
        elif isinstance(route, WebSocketRoute):
            yield f"WS {path}"
        elif getattr(route, "routes", None):  # a mounted app or router
            yield from _walk(route.routes, path)
        elif getattr(route, "methods", None):
            yield from (f"{m} {path}" for m in route.methods - {"HEAD", "OPTIONS"})
        else:
            yield f"ASGI {path or '/'}"


def _server_routes(app: FastAPI) -> set[str]:
    return set(_walk(app.router.routes))


def _listed_routes() -> set[str]:
    """Both ends of the on/off settings, so ``if not setting`` routes are listed too."""
    return _server_routes(create_app(ServerConfig())) | _server_routes(_app())


def test_no_server_worker_serves_a_saved_view() -> None:
    # The stand-in for a withheld view id is keyed by one process (serve/view_ids.py),
    # and `nova server start --workers` runs several.
    of_views = [r for r in _listed_routes() if "/api/views" in r or "/api/console/" in r]
    assert of_views == []


def _app_nova_serve_starts(home: Path) -> FastAPI:
    """The app ``nova serve --topology --tv5`` hands to uvicorn. Nothing listens."""
    started: list[FastAPI] = []
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("NOVAFABRIC_HOME", str(home))
        patch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "audit.jsonl"))
        patch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "dashboard-audit.jsonl"))
        patch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
        patch.delenv("NOVAFABRIC_DB_PATH", raising=False)
        patch.setattr(uvicorn, "run", lambda app, **kwargs: started.append(app))
        result = CliRunner().invoke(
            nova_cli,
            ["serve", "--experimental", "--no-browser", "--topology", "--tv5", "--port", str(port)],
        )
    assert len(started) == 1, f"`nova serve` did not start: {result.output}"
    return started[0]


def _serve_app(home: Path, *, settings_on: bool) -> FastAPI:
    """The app factory with every on/off argument off, or on."""
    parameters = inspect.signature(create_serve_app).parameters.values()
    flags: dict[str, Any] = {
        p.name: settings_on for p in parameters if isinstance(p.default, bool)
    }
    return create_serve_app(token="t" * 32, capsule_dir=home / "capsules", **flags)


def _listed_serve_routes() -> set[str]:
    """What ``nova serve`` mounts, plus both ends of the factory's on/off arguments."""
    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary)
        apps = [
            _app_nova_serve_starts(home),
            _serve_app(home, settings_on=False),
            _serve_app(home, settings_on=True),
        ]
        return {route for app in apps for route in _server_routes(app)}


def _assert_every_serve_route_has_an_interface(routes: set[str]) -> None:
    missing = sorted(routes - set(SERVE_CLI) - set(SERVE_ALLOWED))
    assert not missing, (
        f"{len(missing)} `nova serve` route(s) have no `nova` command and no allow-list "
        f"entry: {missing}. Add each to SERVE_CLI, or to SERVE_ALLOWED with the reason, "
        f"in {Path(__file__).name}."
    )


def test_every_nova_serve_route_has_an_interface() -> None:
    _assert_every_serve_route_has_an_interface(_listed_serve_routes())


def test_the_guard_fails_on_a_new_nova_serve_route() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        app = _serve_app(Path(temporary), settings_on=True)
    added = APIRouter()
    added.add_api_route("/guard-probe", lambda: None, methods=["POST"])
    added.add_api_websocket_route("/guard-probe-stream", lambda websocket: None)
    app.include_router(added, prefix="/api")
    app.mount("/guard-probe-raw", _raw_asgi)

    with pytest.raises(AssertionError) as failure:
        _assert_every_serve_route_has_an_interface(_server_routes(app))

    assert "POST /api/guard-probe" in str(failure.value)
    assert "WS /api/guard-probe-stream" in str(failure.value)
    assert "ASGI /guard-probe-raw" in str(failure.value)


def test_a_route_nova_serve_adds_is_listed() -> None:
    """The command itself is run, so what it adds to the factory's app is listed.

    Not covered: a route behind a ``nova serve`` option other than ``--topology`` and
    ``--tv5``, behind a ``create_app`` argument that is not on/off (it is listed only
    as ``nova serve`` passes it) or behind an environment variable, a route added once
    the server is running, and a path a middleware answers itself. A route that takes
    the kind or format as a parameter is one entry, however many it accepts.
    """
    build_router = cli_serve._build_tv5_router

    def build(token: str) -> tuple[Any, Any]:
        router, pipeline = build_router(token)
        router.add_api_route("/guard-probe", lambda: None)
        return router, pipeline

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli_serve, "_build_tv5_router", build)
        with pytest.raises(AssertionError, match="GET /api/tv5/guard-probe"):
            test_every_nova_serve_route_has_an_interface()


def _assert_every_route_has_an_interface(routes: set[str]) -> None:
    covered = set(CLI) | set(PYTHON_SDK) | set(TYPESCRIPT_SDK) | set(ALLOWED)
    missing = sorted(routes - covered)
    assert not missing, (
        f"{len(missing)} server route(s) have no `nova` command, no SDK method and no "
        f"allow-list entry: {missing}. Add each to CLI, PYTHON_SDK or TYPESCRIPT_SDK, "
        f"or to ALLOWED with the reason, in {Path(__file__).name}."
    )


def test_every_server_route_has_an_interface() -> None:
    _assert_every_route_has_an_interface(_listed_routes())


def test_the_guard_fails_on_a_new_route() -> None:
    app = _app()
    added = APIRouter()
    added.add_api_route("/guard-probe", lambda: None, methods=["POST"])
    added.add_api_websocket_route("/guard-probe-stream", lambda websocket: None)
    app.include_router(added, prefix="/v0")

    with pytest.raises(AssertionError) as failure:
        _assert_every_route_has_an_interface(_server_routes(app))

    assert "POST /v0/guard-probe" in str(failure.value)
    assert "WS /v0/guard-probe-stream" in str(failure.value)


async def _raw_asgi(scope: Any, receive: Any, send: Any) -> None:
    """An ASGI callable with no route table."""


class _AsgiEndpoint:
    """A class endpoint: Starlette gives its route no methods."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """Never called."""


def test_the_guard_sees_mounts_and_routes_without_methods() -> None:
    """What answers inside a raw ASGI mount cannot be listed, only the mount itself.

    So one entry for such a mount covers every path under it, present and future.
    """
    app = _app()
    app.mount("/guard-probe-raw", _raw_asgi)
    app.router.routes.append(Route("/guard-probe-class", _AsgiEndpoint()))
    stream = WebSocketRoute("/stream", lambda websocket: None)
    app.mount("/guard-probe-sub", Router(routes=[stream]))

    with pytest.raises(AssertionError) as failure:
        _assert_every_route_has_an_interface(_server_routes(app))

    assert "ASGI /guard-probe-raw" in str(failure.value)
    assert "ASGI /guard-probe-class" in str(failure.value)
    assert "WS /guard-probe-sub/stream" in str(failure.value)


def test_a_route_behind_a_setting_outside_the_routes_package_is_listed() -> None:
    """Only on/off settings are covered: every one is turned on for the listing.

    Not covered: a route that needs a setting of another kind (a string, a list, an
    optional block such as ``saml``, the storage backend) or an environment variable,
    a route added after ``create_app`` returns, and a path a middleware answers itself.
    """
    def install(app: FastAPI, config: ServerConfig) -> None:
        install_server_observability(app, config)
        if config.webhooks.enabled:
            app.add_api_route("/v0/guard-probe-setting", lambda: None)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(server_app, "install_server_observability", install)
        with pytest.raises(AssertionError, match="GET /v0/guard-probe-setting"):
            test_every_server_route_has_an_interface()


def test_every_router_in_the_routes_package_is_listed() -> None:
    """A router mounted behind a new setting would otherwise never be listed."""
    listed = _listed_routes()
    unlisted: list[str] = []
    for module_info in pkgutil.iter_modules(route_package.__path__):
        module = importlib.import_module(f"{route_package.__name__}.{module_info.name}")
        for router in (v for v in vars(module).values() if isinstance(v, APIRouter)):
            for entry in _walk(router.routes):  # paths carry the router's own prefix
                method, path = entry.split(" ", 1)
                if not {entry, f"{method} /v0{path}"} & listed:
                    unlisted.append(f"{module_info.name}: {entry}")
    assert not unlisted, (
        f"routes defined but not mounted by _app(): {unlisted}. Turn on the setting "
        "that mounts them in _app()."
    )


def test_no_entry_outlives_its_route() -> None:
    entries = set(CLI) | set(PYTHON_SDK) | set(TYPESCRIPT_SDK) | set(ALLOWED)
    stale = sorted(entries - _listed_routes())
    assert not stale, f"entries name routes the server does not mount: {stale}"
    serve_stale = sorted((set(SERVE_CLI) | set(SERVE_ALLOWED)) - _listed_serve_routes())
    assert not serve_stale, f"entries name routes `nova serve` does not mount: {serve_stale}"


def test_allowed_routes_have_a_reason_and_no_interface() -> None:
    reasons = [*ALLOWED.items(), *SERVE_ALLOWED.items()]
    blank = sorted(route for route, reason in reasons if not reason.strip())
    assert not blank, f"allow-list entries without a reason: {blank}"
    outdated = sorted(set(ALLOWED) & (set(CLI) | set(PYTHON_SDK) | set(TYPESCRIPT_SDK)))
    assert not outdated, f"covered now, so remove from ALLOWED: {outdated}"
    serve_outdated = sorted(set(SERVE_ALLOWED) & set(SERVE_CLI))
    assert not serve_outdated, f"covered now, so remove from SERVE_ALLOWED: {serve_outdated}"


def test_named_cli_commands_exist() -> None:
    commands = command_paths()
    named = [*CLI.items(), *SERVE_CLI.items()]
    gone = {route: name for route, name in named if name not in commands}
    assert not gone, f"CLI names commands that `nova` does not have: {gone}"


def test_python_sdk_methods_send_the_route() -> None:
    wrong: dict[str, str] = {}
    for route, (name, call) in PYTHON_SDK.items():
        sent: list[str] = []

        def record(request: httpx.Request, sent: list[str] = sent) -> httpx.Response:
            sent.append(f"{request.method} {request.url.path}")
            return httpx.Response(404)

        with NovaFabricClient(
            "http://nova.test/v0", transport=httpx.MockTransport(record)
        ) as client:
            assert hasattr(client, name), f"NovaFabricClient has no method {name}"
            with pytest.raises(NovaFabricAPIError):
                call(client)
        pattern = re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(route))
        if len(sent) != 1 or not re.fullmatch(pattern, sent[0]):
            wrong[route] = f"{name} sent {sent}"
    assert not wrong, f"SDK methods that do not send their route: {wrong}"


def test_typescript_sdk_methods_name_the_route() -> None:
    source = TYPESCRIPT_CLIENT.read_text(encoding="utf-8")
    wrong = {
        route: name
        for route, name in TYPESCRIPT_SDK.items()
        if f"async {name}(" not in source or f'"{route.replace(" /v0", " ")}"' not in source
    }
    assert not wrong, f"TypeScript client lacks these methods or their routes: {wrong}"
