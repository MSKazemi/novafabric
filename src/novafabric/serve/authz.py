# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Authorization for ``nova serve`` — ADR-0228, first slice.

``nova serve`` authenticated and did not authorize. Possession of the one shared
bearer token granted every endpoint, including ``DELETE /api/runs/{run_id}``,
``POST /api/compliance/pii/erase`` and ``POST /api/admin/roles`` — the last of
which writes the ``role_assignments`` table that ``nova server start`` reads, so
a dashboard credential could mint a server-mode role. This module is the missing
authorization half.

Four decisions from the ADR shape the code, and each is load-bearing:

* **D1/D1a — the scope vocabulary is not new.** ``read``/``operate``/``admin``
  are ADR-0027's Layer A/B/C capability tiers, already applied per-endpoint in
  ``docs/dashboard.md``; ``audit`` is the ``auditor`` role ``server/rbac.Role``
  already defines. Inventing a fourth vocabulary is what guarantees drift.
* **D2 — one declarative table, not 184 decorators.** ADR-0183 froze
  ``serve/app.py``'s inline-route count precisely to stop that module growing.
  A table keyed by ``(method, path_template)`` is reviewable in one diff,
  greppable, and — the reason it wins — *testable for completeness*.
* **D3 — an unclassified route denies.** This is the opposite of the ergonomic
  choice and it is deliberate: defaulting to ``read`` means a forgotten
  classification silently discloses evidence, defaulting to deny means it
  visibly breaks a feature. In an evidence tool a loud failure beats a quiet
  disclosure. :func:`required_scope` returns ``None`` for an unknown route and
  every caller treats ``None`` as deny.
* **D4 — the laptop is unchanged.** The server token holds ``admin``, and an
  issued-token record written before this slice (no ``scope`` field) also holds
  ``admin``. So every credential that exists today is byte-identical in
  behaviour, and authorization only bites once an operator deliberately mints a
  narrower token.

**Deferred, and named so nobody reads silence as coverage:** D6's org/project
override needs a project axis ``serve`` does not have yet (it arrives with
ADR-0229); the ``rbac_store`` role-to-scope mapping is not consulted here, so a
row in ``role_assignments`` grants nothing in ``serve``; and OQ-1 (a
``read``/``read-content`` split), OQ-2 (WebSocket subscriptions in this table;
their routes require ``read`` themselves, see :mod:`novafabric.serve.stream_auth`)
and OQ-3 (``/metrics`` as its own scope) are all open.
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

logger = logging.getLogger(__name__)

__all__ = [
    "DERIVED_ROUTE_BASES",
    "ROUTE_SCOPES",
    "HeldCredential",
    "Scope",
    "at_least",
    "build_authz_dependency",
    "effective_scope",
    "held_credential",
    "grantable_scopes",
    "identity_source_for",
    "parse_scope",
    "record_scope",
    "require_held_scope",
    "required_scope",
    "satisfies",
]


class Scope(str, enum.Enum):
    """Capability tiers for the ``serve`` surface.

    ``public`` is deliberately a member rather than a separate structure: one
    table with one value per route is one place to forget something, and two
    would be two. It is nevertheless **not grantable** — it is a property of a
    route ("needs no credential"), never of a credential. The same shape
    ``server/rbac.Role`` uses for ``auditor``: in the enum, out of the chain.
    """

    public = "public"
    read = "read"
    operate = "operate"
    admin = "admin"
    audit = "audit"


#: The cumulative chain, weakest first: ``admin`` ⊇ ``operate`` ⊇ ``read``.
#: ``audit`` is absent on purpose — see :func:`satisfies`.
_CHAIN: Final[tuple[Scope, ...]] = (Scope.read, Scope.operate, Scope.admin)

#: Scopes a credential may actually hold. ``public`` is not one of them.
_GRANTABLE: Final[frozenset[Scope]] = frozenset(
    {Scope.read, Scope.operate, Scope.admin, Scope.audit}
)


def grantable_scopes() -> frozenset[Scope]:
    """The scopes a credential may hold — everything except ``public``."""
    return _GRANTABLE


def parse_scope(value: object) -> Scope | None:
    """Map a stored scope value to a grantable :class:`Scope`, or ``None``.

    ``None`` means **no scope at all**: the credential authenticates but every
    non-public route denies it. This runs on the request path against data on
    disk, so it never raises. It also never *grants* on doubt. It used to fall
    back to ``admin`` for any unrecognised value, which made a typo such as
    ``"admn"`` in a hand-edited ``tokens.jsonl`` record a full admin credential.

    Matching is exact: ``"Admin"`` and ``" admin"`` are not ``admin``. ``public``
    is a route classification, never a held scope, so it maps to ``None`` too.

    A record with **no** ``scope`` key is a different case. It predates
    ADR-0228 and is legacy ``admin`` (D4); :func:`record_scope` handles that.
    """
    if not isinstance(value, str):
        if value is not None:
            logger.warning("serve authz: non-string scope %r; holding no scope", value)
        return None
    try:
        scope = Scope(value)
    except ValueError:
        logger.warning("serve authz: unrecognised scope %r; holding no scope", value)
        return None
    if scope not in _GRANTABLE:
        logger.warning("serve authz: scope %r is not grantable; holding no scope", value)
        return None
    return scope


def record_scope(record: Mapping[str, Any]) -> Scope | None:
    """The scope an issued-token record actually holds.

    * no ``scope`` key: a record written before ADR-0228, so it is legacy
      ``admin`` (D4). That is the truthful reading of what it could already do;
    * a ``scope`` key whose value :func:`parse_scope` recognises: that scope;
    * any other value, including ``null`` or ``""``: ``None``, which grants no
      scope at all (fail closed).
    """
    if "scope" not in record:
        return LEGACY_SCOPE
    return parse_scope(record["scope"])


def satisfies(held: Scope, required: Scope) -> bool:
    """Return True if a credential holding *held* may call a route needing *required*.

    The rules, in the order they are checked:

    * a ``public`` route is satisfied by anything, including nothing;
    * ``admin`` is a super-scope and satisfies every requirement — including
      ``audit``. That is not a new rule invented here: ``server/rbac._satisfies``
      already short-circuits on ``Role.admin`` before its ``auditor`` branch, and
      having the two surfaces disagree about what admin means would be worse
      than either answer;
    * ``audit`` satisfies ``audit`` and ``read``, and **nothing else, at any
      level** — the persona must see more evidence than an ordinary reader while
      being structurally incapable of changing anything;
    * otherwise the cumulative chain decides.

    ``held`` is never ``public``: :func:`parse_scope` cannot produce it and no
    credential is issued with it. Passing it anyway is treated as holding
    nothing, which is the safe reading.
    """
    if required is Scope.public:
        return True
    if held is Scope.admin:
        return True
    if held is Scope.audit:
        return required in (Scope.audit, Scope.read)
    if required is Scope.audit:
        # Only audit and admin reach the audit trail; both are handled above.
        return False
    if held not in _CHAIN or required not in _CHAIN:
        return False
    return _CHAIN.index(held) >= _CHAIN.index(required)


# ---------------------------------------------------------------------------
# The route table (D2)
# ---------------------------------------------------------------------------
#
# Every HTTP route this app can mount, keyed by ``(method, path_template)`` —
# the template exactly as FastAPI reports it on ``request.scope["route"].path``,
# router prefixes included. 313 entries at the time of writing: 233 ``read``,
# 34 ``admin``, 31 ``operate``, 8 ``public``, 7 ``audit``.
#
# How a route earned its classification, so the next person can apply the same
# rule instead of guessing:
#
# * ``public`` — the routes that carry no auth dependency: the ones that had
#   none when the table was written, and ``/api/session``, which checks the
#   ticket, token or cookie it is given itself.
#   (``GET /api/runs/stream`` looks unauthenticated and is not: SSE cannot use
#   a streaming ``Depends``, so it validates the token inline. It is ``read``.)
# * ``admin`` — irreversible, privilege-affecting, key-handling, or it spawns
#   user code: deletion, crypto-shredding, seal bypass, signing, ratchet
#   rotation, role and token management, DB upgrade, and the three real replay
#   modes. Everything under ``/api/admin/`` is admin by prefix, including the
#   harmless-looking ``GET /api/admin/new-run-id``: a uniform prefix rule is one
#   a reviewer can check by eye, and the cost of being wrong in this direction
#   is a broken feature rather than a disclosure.
# * ``audit`` — the response reveals *who did what*: the audit trail itself and
#   the recorded policy decisions. That is the whole rule; it keeps the
#   orthogonal scope tight and means an ``audit`` holder always sees strictly
#   more than a ``read`` holder.
# * ``operate`` — a mutation that is bounded and reversible: register, promote,
#   score, hold, incident, alias, ingest.
# * ``read`` — everything else, **including a POST whose only effect is to
#   compute and return**. Verb is not capability: ``POST /api/query``,
#   ``POST /api/kg/blast-radius`` ("Read-only" in its own docstring),
#   ``POST /api/mcp/scan``, ``POST /api/policy/check`` and the whole
#   ``/api/compliance/export/*`` family (each builds inside a
#   ``TemporaryDirectory`` and returns the bytes — checked, not assumed) change
#   nothing. Classifying them ``operate`` would have locked an auditor out of
#   the exports that are the point of the auditor persona.
#   ``POST /api/policy/check`` is ``read`` for the *packaged* policies only:
#   a request that carries its own Rego (``policy_source``) is refused below
#   ``admin`` inside the route (:func:`require_held_scope`, serve-01).
#   Likewise the RO-Crate, audit-bundle and BagIt exports are ``read``, and a
#   body that sets ``allow_unsafe_skips`` needs ``operate``, the scope of the
#   evidence export route that takes the same field.
# * **a derived route is never weaker than its base.** An ``/export``,
#   ``/download`` or format variant returns the same rows as the route it is
#   derived from, so it needs at least that route's scope. Where one template
#   stands for many bases (``/api/reports/{report_id}/export`` renders *any*
#   report), :data:`DERIVED_ROUTE_BASES` resolves the base per request
#   (serve-02: a read token exported the audit-scoped reports).
#
# A route absent from this table is denied to everyone (D3). That is not a
# failure mode to design around — ``tests/serve/test_authz_route_table.py``
# fails CI on the first unclassified route, so the deny path should never be
# reached in a released build.
ROUTE_SCOPES: Final[dict[tuple[str, str], Scope]] = {
    # The "dashboard static is missing" placeholder, registered only when
    # nobody mounts a static site. It carries no capsule content and answers
    # without a credential, exactly like the landing page it stands in for.
    ("GET", "/"): Scope.public,
    ("GET", "/api/adapters"): Scope.read,
    ("GET", "/api/admin/api-keys"): Scope.admin,
    ("POST", "/api/admin/flush-jwks-cache"): Scope.admin,
    ("GET", "/api/admin/new-run-id"): Scope.admin,
    ("POST", "/api/admin/rebuild-metadata-db"): Scope.admin,
    ("POST", "/api/admin/reindex-runs"): Scope.admin,
    ("GET", "/api/admin/roles"): Scope.admin,
    ("POST", "/api/admin/roles"): Scope.admin,
    ("DELETE", "/api/admin/roles/{subject}/{role}"): Scope.admin,
    ("GET", "/api/admin/tokens"): Scope.admin,
    ("POST", "/api/admin/tokens"): Scope.admin,
    ("DELETE", "/api/admin/tokens/{fingerprint}"): Scope.admin,
    ("POST", "/api/aibom/generate"): Scope.operate,
    ("GET", "/api/aibom/status"): Scope.read,
    ("GET", "/api/alerts/recent"): Scope.read,
    ("GET", "/api/analytics/summary"): Scope.read,
    ("GET", "/api/assets"): Scope.read,
    ("POST", "/api/assets"): Scope.operate,
    ("POST", "/api/assets/register-from-yaml"): Scope.operate,
    ("GET", "/api/assets/{asset_id}"): Scope.read,
    ("GET", "/api/assets/{asset_id}/approvals"): Scope.read,
    ("POST", "/api/assets/{asset_id}/approve"): Scope.operate,
    ("POST", "/api/assets/{asset_id}/eval"): Scope.operate,
    ("GET", "/api/assets/{asset_id}/eval-history"): Scope.read,
    ("POST", "/api/assets/{asset_id}/promote"): Scope.operate,
    ("GET", "/api/assets/{name}/diff"): Scope.read,
    ("POST", "/api/assets/{name}/rollback"): Scope.operate,
    ("DELETE", "/api/assets/{name}/{version}"): Scope.admin,
    ("GET", "/api/assets/{name}/{version}"): Scope.read,
    ("POST", "/api/assets/{name}/{version}/eval"): Scope.operate,
    ("POST", "/api/assets/{name}/{version}/promote"): Scope.operate,
    ("GET", "/api/assure/{run_id}"): Scope.read,
    ("GET", "/api/audit"): Scope.audit,
    ("POST", "/api/capsule-migrate"): Scope.admin,
    ("GET", "/api/compliance/annex-iv"): Scope.read,
    ("POST", "/api/compliance/audit/bundle"): Scope.read,
    ("GET", "/api/compliance/audit/coverage"): Scope.read,
    ("GET", "/api/compliance/audit/map"): Scope.read,
    ("POST", "/api/compliance/audit/report"): Scope.read,
    ("POST", "/api/compliance/audit/verify"): Scope.read,
    ("POST", "/api/compliance/erasure/request"): Scope.admin,
    ("GET", "/api/compliance/erasure/status"): Scope.read,
    ("POST", "/api/compliance/euaiact/export"): Scope.read,
    ("GET", "/api/compliance/euaiact/status"): Scope.read,
    ("POST", "/api/compliance/examiner/{format}"): Scope.read,
    ("POST", "/api/compliance/export/aibom"): Scope.read,
    ("POST", "/api/compliance/export/c2pa"): Scope.read,
    ("POST", "/api/compliance/export/hipaa-proof"): Scope.read,
    ("GET", "/api/compliance/export/kinds"): Scope.read,
    ("POST", "/api/compliance/export/nist-rmf"): Scope.read,
    ("POST", "/api/compliance/export/rocrate"): Scope.read,
    ("POST", "/api/compliance/export/ropa"): Scope.read,
    ("POST", "/api/compliance/export/{kind}"): Scope.read,
    ("GET", "/api/compliance/nis2"): Scope.read,
    ("POST", "/api/compliance/pii/erase"): Scope.admin,
    ("GET", "/api/compliance/subject-proof"): Scope.read,
    ("POST", "/api/cost/attribute"): Scope.read,
    ("POST", "/api/cost/fairness"): Scope.read,
    ("GET", "/api/cost/pricing"): Scope.read,
    ("GET", "/api/cost/report"): Scope.read,
    ("POST", "/api/cost/usage-breakdown"): Scope.read,
    ("POST", "/api/db/upgrade"): Scope.admin,
    ("GET", "/api/diff"): Scope.read,
    ("GET", "/api/docs"): Scope.public,
    ("GET", "/api/doctor"): Scope.read,
    ("POST", "/api/eval/compare"): Scope.read,
    ("POST", "/api/eval/run"): Scope.operate,
    ("GET", "/api/eval/suites"): Scope.read,
    ("GET", "/api/evidence"): Scope.read,
    ("GET", "/api/evidence/completeness/{run_id}"): Scope.read,
    ("GET", "/api/evidence/{bundle_id}"): Scope.read,
    ("GET", "/api/evidence/{bundle_id}/download"): Scope.read,
    # Mints a single-use ticket the download route accepts instead of the token;
    # same scope as the download it stands in for.
    ("POST", "/api/evidence/{bundle_id}/download-ticket"): Scope.read,
    ("POST", "/api/evidence/{bundle_id}/verify"): Scope.read,
    ("POST", "/api/evidence/{run_id}"): Scope.operate,
    ("POST", "/api/evidence/{run_id}/bind"): Scope.operate,
    ("GET", "/api/governance/classify"): Scope.read,
    ("POST", "/api/governance/classify-manual"): Scope.operate,
    ("GET", "/api/governance/vocabularies"): Scope.read,
    ("GET", "/api/health"): Scope.public,
    ("GET", "/api/holds"): Scope.read,
    ("POST", "/api/holds"): Scope.operate,
    # Release is admin (ADR-0031 §3): once a delete follows it, it is not reversible.
    ("POST", "/api/holds/{hold_id}/release"): Scope.admin,
    ("GET", "/api/incidents"): Scope.read,
    ("POST", "/api/incidents"): Scope.operate,
    ("GET", "/api/incidents/{incident_id}"): Scope.read,
    ("GET", "/api/incidents/{incident_id}/export"): Scope.read,
    ("POST", "/api/incidents/{incident_id}/transition"): Scope.operate,
    ("GET", "/api/infra/backups"): Scope.read,
    ("GET", "/api/infra/collector"): Scope.read,
    ("POST", "/api/ingest-capsule"): Scope.operate,
    ("GET", "/api/kg/agents/{agent_id}/edges"): Scope.read,
    ("GET", "/api/kg/aliases"): Scope.read,
    ("POST", "/api/kg/aliases"): Scope.operate,
    ("POST", "/api/kg/attack-path"): Scope.read,
    ("POST", "/api/kg/blast-radius"): Scope.read,
    ("POST", "/api/kg/detect"): Scope.read,
    ("GET", "/api/kg/entity-queue"): Scope.read,
    ("GET", "/api/kg/entity-queue/stats"): Scope.read,
    ("POST", "/api/kg/entity-queue/{item_id}/approve"): Scope.operate,
    ("POST", "/api/kg/entity-queue/{item_id}/reject"): Scope.operate,
    ("POST", "/api/kg/ingest"): Scope.operate,
    ("POST", "/api/kg/ingest-all"): Scope.operate,
    ("POST", "/api/kg/init"): Scope.admin,
    ("GET", "/api/kg/status"): Scope.read,
    ("GET", "/api/kg/topology"): Scope.read,
    ("GET", "/api/lineage-store/profile"): Scope.read,
    ("GET", "/api/lineage/blast-radius/{ref:path}"): Scope.read,
    ("GET", "/api/lineage/edges"): Scope.read,
    ("POST", "/api/lineage/export-prov"): Scope.read,
    ("POST", "/api/lineage/import"): Scope.operate,
    ("GET", "/api/lineage/provenance/{ref:path}"): Scope.read,
    ("GET", "/api/lineage/replay-chain/{run_id}"): Scope.read,
    ("GET", "/api/lineage/time-travel/{ref:path}"): Scope.read,
    ("GET", "/api/lineage/{run_id}/emit-openlineage"): Scope.read,
    ("POST", "/api/mcp/risk-report"): Scope.read,
    ("POST", "/api/mcp/scan"): Scope.read,
    ("GET", "/api/openapi.json"): Scope.public,
    ("GET", "/api/ops/daemon-status"): Scope.read,
    ("POST", "/api/otlp/v1/logs"): Scope.operate,
    ("POST", "/api/otlp/v1/traces"): Scope.operate,
    ("GET", "/api/policy/capture-level"): Scope.read,
    ("POST", "/api/policy/capture-level"): Scope.read,
    ("POST", "/api/policy/check"): Scope.read,
    ("GET", "/api/policy/explain"): Scope.audit,
    ("GET", "/api/policy/list"): Scope.read,
    ("GET", "/api/policy/recent-decisions"): Scope.audit,
    ("POST", "/api/policy/sign"): Scope.admin,
    ("POST", "/api/policy/test"): Scope.read,
    ("POST", "/api/query"): Scope.read,
    # The console's read operations (`nova serve --console-read`, experimental). Each
    # entry repeats the scope declared in serve/console_read.py; the router refuses to be
    # built when the two differ.
    # Its upload checks (serve/console_upload.py): they read an uploaded file, and no store
    # but the run it names.
    ("POST", "/api/console/read/a2a-card-verify"): Scope.read,
    ("POST", "/api/console/read/assure-alarm-check"): Scope.read,
    ("POST", "/api/console/read/assure-impact-report"): Scope.read,
    ("POST", "/api/console/read/assure-run-check"): Scope.read,
    ("POST", "/api/console/read/passport-verify"): Scope.read,
    ("POST", "/api/console/read/mcp-card-validate"): Scope.read,
    ("POST", "/api/console/read/eval-dataset-version-verify"): Scope.read,
    ("POST", "/api/console/read/replay-equivalence-check"): Scope.read,
    ("POST", "/api/console/read/insurance-sla-verify"): Scope.read,
    ("POST", "/api/console/read/insurance-coverage-check"): Scope.read,
    ("POST", "/api/console/read/assure-baseline-verify"): Scope.read,
    ("POST", "/api/console/read/eval-suite-chain-verify"): Scope.read,
    ("POST", "/api/console/read/safety-case-verify"): Scope.read,
    ("POST", "/api/console/read/evidence-runai-verify"): Scope.read,
    ("POST", "/api/console/read/search"): Scope.read,
    ("POST", "/api/console/read/session-show"): Scope.read,
    ("POST", "/api/console/read/view-show"): Scope.read,
    ("POST", "/api/console/read/trend"): Scope.read,
    ("POST", "/api/console/read/mcp-card-show"): Scope.read,
    ("POST", "/api/console/read/annotate-queue-list"): Scope.read,
    ("POST", "/api/console/read/consent-verify"): Scope.read,
    ("POST", "/api/console/read/eval-score-config-list"): Scope.read,
    ("POST", "/api/console/read/hitl-context-verify"): Scope.read,
    ("POST", "/api/console/read/model-chain-verify"): Scope.read,
    ("POST", "/api/console/read/embodied-trajectory-verify"): Scope.read,
    ("POST", "/api/console/read/science-lab-verify"): Scope.read,
    ("POST", "/api/console/read/science-receipt-verify"): Scope.read,
    ("POST", "/api/console/read/label-get"): Scope.read,
    ("POST", "/api/console/read/label-history"): Scope.read,
    ("POST", "/api/console/read/label-list"): Scope.read,
    ("POST", "/api/console/read/label-status"): Scope.read,
    ("POST", "/api/console/read/pricing-show"): Scope.read,
    ("POST", "/api/console/read/prompt-diff"): Scope.read,
    ("POST", "/api/console/read/prompt-get"): Scope.read,
    ("POST", "/api/console/read/prompt-history"): Scope.read,
    ("POST", "/api/console/read/session-list"): Scope.read,
    ("POST", "/api/console/read/view-list"): Scope.read,
    ("POST", "/api/console/read/science-instrument-show"): Scope.read,
    ("POST", "/api/console/read/science-lab-show"): Scope.read,
    ("POST", "/api/console/read/embodied-odd-show"): Scope.read,
    ("POST", "/api/console/read/embodied-sim2real-show"): Scope.read,
    ("POST", "/api/console/read/embodied-sim2real-verify"): Scope.read,
    ("POST", "/api/console/read/embodied-teleop-list"): Scope.read,
    ("POST", "/api/console/read/embodied-timing-show"): Scope.read,
    ("POST", "/api/console/read/safety-control-show"): Scope.read,
    ("POST", "/api/console/read/safety-signal-list"): Scope.read,
    ("POST", "/api/console/read/safety-tripwire-list"): Scope.read,
    ("POST", "/api/console/read/annotate-queue-show"): Scope.read,
    ("POST", "/api/console/read/comment-list"): Scope.read,
    ("POST", "/api/console/read/eval-score-list"): Scope.read,
    ("POST", "/api/console/read/experiment-list"): Scope.read,
    ("POST", "/api/console/read/experiment-show"): Scope.read,
    ("POST", "/api/console/read/experiment-compare"): Scope.read,
    ("POST", "/api/console/read/jobs-list"): Scope.read,
    ("POST", "/api/console/read/jobs-status"): Scope.read,
    ("POST", "/api/console/read/preservation-reseal-verify"): Scope.read,
    ("POST", "/api/console/read/preservation-ltv-verify"): Scope.read,
    ("POST", "/api/console/read/trust-path-verify"): Scope.read,
    ("POST", "/api/console/read/ledger-status"): Scope.read,
    ("POST", "/api/console/read/pii-status"): Scope.admin,
    ("POST", "/api/console/read/retention-status"): Scope.read,
    ("POST", "/api/console/read/retention-plan"): Scope.read,
    ("POST", "/api/console/read/retention-explain"): Scope.read,
    ("POST", "/api/console/read/capture-ui-show"): Scope.read,
    ("POST", "/api/console/read/capture-ui-verify"): Scope.read,
    ("POST", "/api/console/read/media-list"): Scope.read,
    ("POST", "/api/console/read/provenance-show"): Scope.read,
    ("POST", "/api/console/read/provenance-verify"): Scope.read,
    ("POST", "/api/console/read/provenance-watermark-show"): Scope.read,
    ("POST", "/api/console/read/memory-trace"): Scope.read,
    ("POST", "/api/console/read/aibom-validate"): Scope.read,
    ("POST", "/api/console/read/eval-card-show"): Scope.read,
    ("POST", "/api/console/read/eval-card-verify"): Scope.read,
    ("POST", "/api/console/read/eval-score-config-get"): Scope.read,
    ("POST", "/api/console/read/eval-score-config-show"): Scope.read,
    ("POST", "/api/console/read/prompt-list"): Scope.read,
    ("POST", "/api/console/read/insights"): Scope.read,
    ("POST", "/api/console/read/energy-verify"): Scope.read,
    ("POST", "/api/console/read/ledger-verify"): Scope.read,
    ("POST", "/api/console/read/kg-query"): Scope.read,
    ("POST", "/api/console/read/kg-audit"): Scope.audit,
    # ADR-0235/0236 Dashboards view: list/show/export the user's own widget
    # files and run a widget's stored, DSL-validated query. Nothing is written.
    # ADR-0232 D4: saved views are the ADR-0130 `nova view` files. Writes change
    # project files (not evidence), so they are `operate` and audited.
    ("GET", "/api/views"): Scope.read,
    ("POST", "/api/views"): Scope.operate,
    ("DELETE", "/api/views/{view_id}"): Scope.operate,
    ("GET", "/api/dashboards"): Scope.read,
    # Write path (experimental): `validate` is a dry run that computes and returns
    # (read, like POST /api/query); `apply` changes project files, not evidence,
    # so it is `operate` and audited, like saved views and holds.
    ("POST", "/api/dashboards/validate"): Scope.read,
    ("POST", "/api/dashboards/apply"): Scope.operate,
    ("GET", "/api/dashboards/{dashboard_id}"): Scope.read,
    ("GET", "/api/dashboards/{dashboard_id}/export"): Scope.read,
    ("GET", "/api/dashboard-widgets/{widget_id}/data"): Scope.read,
    ("GET", "/api/dashboard-widgets/{widget_id}/export"): Scope.read,
    ("POST", "/api/evidence/cart/export"): Scope.admin,
    ("POST", "/api/evidence/cart/preview"): Scope.admin,
    ("GET", "/api/filter/parse"): Scope.read,
    ("GET", "/api/filter/runs"): Scope.read,
    ("GET", "/api/filter/suggest"): Scope.read,
    ("GET", "/api/report"): Scope.read,
    ("GET", "/api/reports/alert-digest"): Scope.read,
    ("GET", "/api/reports/api-key-inventory"): Scope.admin,
    ("GET", "/api/reports/capsule-compare"): Scope.read,
    ("GET", "/api/reports/catalog"): Scope.read,
    ("GET", "/api/reports/compliance-posture"): Scope.read,
    ("GET", "/api/reports/cost-burn"): Scope.read,
    ("GET", "/api/reports/dashboard-audit"): Scope.audit,
    ("GET", "/api/reports/eval-regression"): Scope.read,
    ("GET", "/api/reports/evidence-inventory"): Scope.read,
    ("GET", "/api/reports/executive-summary"): Scope.read,
    ("GET", "/api/reports/policy-audit"): Scope.audit,
    ("GET", "/api/reports/release-comparison"): Scope.read,
    ("GET", "/api/reports/run-history"): Scope.read,
    ("GET", "/api/reports/seal-verification"): Scope.read,
    ("GET", "/api/reports/throughput"): Scope.read,
    # Floor only: the effective scope is the exported report's own — see
    # DERIVED_ROUTE_BASES and effective_scope().
    ("GET", "/api/reports/{report_id}/export"): Scope.read,
    ("GET", "/api/runs"): Scope.read,
    ("GET", "/api/runs/cost-summary"): Scope.read,
    ("GET", "/api/runs/search"): Scope.read,
    ("GET", "/api/runs/stream"): Scope.read,
    ("GET", "/api/runs/suggest-register"): Scope.read,
    ("DELETE", "/api/runs/{run_id}"): Scope.admin,
    ("GET", "/api/runs/{run_id}"): Scope.read,
    ("GET", "/api/runs/{run_id}/children"): Scope.read,
    ("GET", "/api/runs/{run_id}/diagnose"): Scope.read,
    ("GET", "/api/runs/{run_id}/energy"): Scope.read,
    ("POST", "/api/runs/{run_id}/export-system-card"): Scope.admin,
    ("GET", "/api/runs/{run_id}/file/{filepath:path}"): Scope.read,
    ("GET", "/api/runs/{run_id}/forensics-timeline"): Scope.read,
    ("GET", "/api/runs/{run_id}/ledger"): Scope.read,
    ("POST", "/api/runs/{run_id}/redact"): Scope.admin,
    ("GET", "/api/runs/{run_id}/redaction-proof"): Scope.read,
    ("GET", "/api/runs/{run_id}/redaction-xray"): Scope.read,
    ("POST", "/api/runs/{run_id}/replay/dry-run"): Scope.operate,
    ("POST", "/api/runs/{run_id}/replay/exact"): Scope.admin,
    ("POST", "/api/runs/{run_id}/replay/forensic"): Scope.admin,
    ("POST", "/api/runs/{run_id}/replay/semantic"): Scope.admin,
    ("GET", "/api/runs/{run_id}/replayability"): Scope.read,
    ("GET", "/api/runs/{run_id}/run-lineage"): Scope.read,
    ("GET", "/api/runs/{run_id}/safety-case"): Scope.read,
    ("GET", "/api/runs/{run_id}/scan-secrets"): Scope.read,
    ("POST", "/api/runs/{run_id}/scores"): Scope.operate,
    ("GET", "/api/runs/{run_id}/tool-permission-events"): Scope.read,
    ("GET", "/api/runs/{run_id}/tree"): Scope.read,
    ("GET", "/api/runs/{run_id}/trust-radar"): Scope.read,
    ("POST", "/api/runs/{run_id}/validate"): Scope.read,
    ("POST", "/api/runs/{run_id}/validate-distributed"): Scope.read,
    ("POST", "/api/runs/{run_id}/verify"): Scope.read,
    ("GET", "/api/schema/list"): Scope.read,
    ("GET", "/api/seal/log/verify"): Scope.read,
    ("GET", "/api/seal/policy"): Scope.read,
    ("POST", "/api/seal/ratchet/init"): Scope.admin,
    ("POST", "/api/seal/ratchet/rotate"): Scope.admin,
    ("GET", "/api/seal/ratchet/status"): Scope.read,
    ("POST", "/api/seal/sigstore/sign"): Scope.admin,
    ("POST", "/api/seal/sigstore/verify"): Scope.read,
    ("POST", "/api/seal/{capsule_id}/bypass"): Scope.admin,
    ("GET", "/api/seal/{capsule_id}/proposals"): Scope.read,
    ("POST", "/api/seal/{capsule_id}/verify"): Scope.read,
    # A browser session (cookie). Public because the route authenticates what it
    # is given itself: a link ticket or a Bearer token to open, the cookie to end.
    ("POST", "/api/session"): Scope.public,
    ("DELETE", "/api/session"): Scope.public,
    # Mints a single-use ticket for one live stream; every stream is ``read``.
    ("POST", "/api/stream-ticket"): Scope.read,
    ("GET", "/api/stats"): Scope.read,
    ("GET", "/api/storage/inspect/{run_id}"): Scope.read,
    ("GET", "/api/storage/manifest-chain"): Scope.read,
    ("GET", "/api/storage/stats"): Scope.read,
    ("GET", "/api/storage/validate"): Scope.read,
    ("POST", "/api/topology/credential"): Scope.admin,
    ("POST", "/api/topology/seed"): Scope.operate,
    ("GET", "/api/topology/snapshot"): Scope.read,
    ("GET", "/api/tv5/live"): Scope.read,
    ("GET", "/api/tv5/snapshot/{window_id}"): Scope.read,
    ("GET", "/api/tv5/windows"): Scope.read,
    ("POST", "/api/validate-spec"): Scope.read,
    ("GET", "/api/version"): Scope.read,
    ("GET", "/livez"): Scope.public,
    ("GET", "/metrics"): Scope.read,
    ("GET", "/metrics/stream"): Scope.read,
    ("GET", "/readyz"): Scope.public,
    ("GET", "/topology/cluster-edges"): Scope.read,
    ("GET", "/topology/cluster-list"): Scope.read,
    ("GET", "/topology/clusters"): Scope.read,
    ("GET", "/v1/kg/audit"): Scope.audit,
    ("GET", "/v1/kg/query"): Scope.read,
    ("GET", "/v1/kg/status"): Scope.read,
}


def required_scope(method: str, path_template: str) -> Scope | None:
    """The scope a route needs, or ``None`` when it is not classified.

    ``None`` means **deny** (D3), never "allow" and never "read". Returning a
    sentinel rather than raising keeps the decision at the call site, where the
    denial can be audited with the route that caused it.
    """
    return ROUTE_SCOPES.get((method.upper(), path_template))


#: Templates whose capability depends on a path parameter: ``(param, base_fmt)``.
#: ``GET /api/reports/{report_id}/export`` renders whichever report the id
#: names, so one table row would grant every report at one scope. That is how a
#: read token exported the ``audit``-scoped ``dashboard-audit`` and
#: ``policy-audit`` reports and the ``admin``-scoped ``api-key-inventory``
#: (serve-02). The export instead needs the scope of ``base_fmt.format(value)``.
DERIVED_ROUTE_BASES: Final[dict[tuple[str, str], tuple[str, str]]] = {
    ("GET", "/api/reports/{report_id}/export"): ("report_id", "/api/reports/{}"),
}


def at_least(stronger: Scope, weaker: Scope) -> bool:
    """True if every credential satisfying *stronger* also satisfies *weaker*."""
    return all(
        satisfies(held, weaker) for held in _GRANTABLE if satisfies(held, stronger)
    )


def _join(a: Scope, b: Scope) -> Scope:
    """The weakest scope that is at least both *a* and *b*.

    ``audit`` and ``operate`` are incomparable, and only ``admin`` is at least
    both, so the join of an incomparable pair is ``admin``.
    """
    if at_least(a, b):
        return a
    if at_least(b, a):
        return b
    return Scope.admin


def effective_scope(
    method: str, path_template: str, path_params: Mapping[str, Any]
) -> Scope | None:
    """The scope this request needs: the table's, raised to a derived route's base.

    For a template in :data:`DERIVED_ROUTE_BASES` the result is the join of the
    template's own scope and the base route's scope. A base that is **not
    classified** (an unknown report id, or a report added without a base route)
    yields ``admin``: a forgotten classification breaks the export for
    non-admins rather than disclosing it (D3's rule, applied per value).
    """
    required = required_scope(method, path_template)
    rule = DERIVED_ROUTE_BASES.get((method.upper(), path_template))
    if required is None or rule is None:
        return required
    param, base_fmt = rule
    value = path_params.get(param)
    if not isinstance(value, str) or not value or "/" in value:
        return _join(required, Scope.admin)
    base = required_scope(method, base_fmt.format(value))
    if base is None:
        return _join(required, Scope.admin)
    if base is Scope.public:
        return required
    return _join(required, base)


# ---------------------------------------------------------------------------
# Enforcement (D2 hook, D3 deny, D7 audit)
# ---------------------------------------------------------------------------

#: Scope held by the shared ``.serve-token`` and by any issued-token record
#: written before this slice existed. Both could already do everything, so
#: ``admin`` is the truthful reading, and it is what keeps D4's "the laptop is
#: unchanged" promise literally true rather than approximately.
LEGACY_SCOPE: Final[Scope] = Scope.admin


#: Audit subject for a request that presented no credential this server knows.
ANONYMOUS_SUBJECT: Final[str] = "anonymous"


def resolve_scope(candidate: str, *, server_token: str) -> tuple[str, Scope | None] | None:
    """Map a presented credential to ``(subject, scope)``, or ``None`` if unknown.

    ``None`` means "this is not a credential I recognise". On a *classified*
    route the caller must then **defer**, not deny: the route's own
    ``verify_token`` answers 401. A 403 there would answer the wrong question
    (AC6). An *unclassified* route is denied whatever this returns (D3).

    A recognised credential whose record carries an unrecognised scope resolves
    to ``(subject, None)``. It is authenticated and holds **no** scope, so every
    non-public route denies it (see :func:`record_scope`).
    """
    from novafabric.serve import token_store
    from novafabric.serve.auth import token_matches

    if server_token and token_matches(candidate, server_token):
        return "local", LEGACY_SCOPE
    record = token_store.find_active(candidate)
    if record is None:
        return None
    subject = str(record.get("fingerprint", "")) or "issued"
    return subject, record_scope(record)


def identity_source_for(subject: str) -> str:
    """How well the actor behind *subject* is known (ADR-0231 D3).

    ``local`` is the one shared ``.serve-token`` that every operator pastes into
    a browser, so it identifies a *session*, never a person — the honest answer
    is ``shared-token``. An issued token is minted deliberately, per-holder, with
    its own fingerprint and scope, so it is ``credential``. An anonymous caller is
    known even less well than a shared token; ``shared-token`` is the weakest grade
    the audit vocabulary has, so it is recorded as that rather than inventing one.

    The distinction is the whole point: an audit log that says ``shared-token``
    is honestly weak evidence, while the same fingerprint under a field named
    ``user`` is dishonestly strong evidence.
    """
    return "shared-token" if subject in ("local", ANONYMOUS_SUBJECT) else "credential"


def _audit_denial(
    *,
    subject: str,
    method: str,
    path: str,
    required: Scope | None,
    held: Scope | None,
    identity_source: str = "shared-token",
) -> None:
    """Record one 403 (D7). Never raises — a failed audit must not mask the denial.

    Only the *denial* is logged. A 401 writes nothing, because a 401 is usually
    a stale browser tab and logging the credential that produced it would
    recreate the defect v0.98.0 closed by taking the bearer token off the
    logger. Nothing written here contains the presented secret: ``subject`` is
    either ``"local"`` or a token *fingerprint*.
    """
    try:
        from novafabric.serve import audit

        audit.append(
            action="authz.denied",
            args={"method": method, "route": path},
            cli_equivalent="",
            actor_token_fp=subject,
            result="denied",
            error="insufficient_scope",
            # ADR-0231 D4: first-class, not buried in `args`. A SIEM rule that
            # has to reach into a free-form payload to find the scopes is a rule
            # that breaks the next time the payload shape changes.
            required_scope=required.value if required else "unclassified",
            held_scope=held.value if held else "none",
            resource=f"{method} {path}",
            identity_source=identity_source,
            actor_id=subject if identity_source != "shared-token" else None,
        )
    except Exception:  # noqa: BLE001 — an audit failure must never grant access
        logger.exception("serve authz: failed to record a 403; the denial still stands")


@dataclass(frozen=True)
class HeldCredential:
    """What the app-level dependency established about an *admitted* request."""

    subject: str
    scope: Scope


def held_credential(connection: Any) -> HeldCredential | None:
    """The credential :func:`build_authz_dependency` admitted, or ``None``.

    ``None`` means the dependency recorded nothing — a public route, or a
    request it deferred to the route's own 401. Callers treat that as holding
    no scope.
    """
    held = getattr(getattr(connection, "state", None), "nova_authz", None)
    return held if isinstance(held, HeldCredential) else None


def require_held_scope(connection: Any, required: Scope, *, capability: str) -> None:
    """Refuse (403, audited) unless the request's credential satisfies *required*.

    For a capability that a route's table scope does not cover on its own:
    ``POST /api/policy/check`` is ``read`` for the packaged policies, but
    evaluating the caller's own Rego is ``admin`` (serve-01). The route stays
    one table row; the stronger requirement is checked here, after the body is
    known, and denied exactly like a table denial (D7).
    """
    from fastapi import HTTPException, status

    held = held_credential(connection)
    if held is not None and satisfies(held.scope, required):
        return
    subject = held.subject if held is not None else ANONYMOUS_SUBJECT
    scope = getattr(connection, "scope", {}) or {}
    method = str(scope.get("method", "")).upper()
    route = getattr(scope.get("route"), "path", None) or "<unmatched>"
    _audit_denial(
        subject=subject,
        method=method,
        path=f"{route} [{capability}]",
        required=required,
        held=held.scope if held is not None else None,
        identity_source=identity_source_for(subject),
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=(
            f"scope '{required.value}' required to {capability}; "
            + (
                f"credential holds '{held.scope.value}'"
                if held is not None
                else "credential holds no recognised scope"
            )
        ),
    )


def build_authz_dependency(server_token: str) -> Callable[..., Any]:
    """Build the single app-level dependency that enforces :data:`ROUTE_SCOPES`.

    One dependency, mounted once on the app, is what D2 buys over 184
    decorators: every route inherits it — including routers included after
    ``create_app`` returns, such as TV-5 — so a new endpoint cannot be added
    *without* enforcement, only without a *classification*, and D3 turns that
    into a loud failure.

    It runs before each route's own ``Depends(verify_token)`` and is careful not
    to pre-empt it on a *classified* route: an absent or unrecognised credential
    returns silently so the route answers 401. An *unclassified* route is the
    exception. It is denied to every caller, anonymous ones included (D3),
    because a route nobody classified may also be a route nobody gave
    ``verify_token``, and deferring to a dependency that is not there would
    serve it to the world.
    """
    from fastapi import Header, HTTPException, Query, status
    from starlette.requests import HTTPConnection

    from novafabric.serve.auth import extract_bearer

    async def enforce_scope(
        connection: HTTPConnection,
        t: str | None = Query(default=None, alias="token"),
        authorization: str | None = Header(default=None),
    ) -> None:
        # ``HTTPConnection`` rather than ``Request`` because an app-level
        # dependency is attached to **every** route, WebSockets included, and
        # FastAPI hands a WebSocket route a ``WebSocket`` — asking for a
        # ``Request`` there fails with a missing-argument TypeError at connect
        # time. ``HTTPConnection`` is the common base of both and is what makes
        # one dependency legal on both kinds of route.
        scope = connection.scope
        if scope.get("type") != "http":
            # This table classifies HTTP routes (ADR-0228 OQ-2). Each WebSocket
            # route checks for itself, before accept(): the Host header, the Origin
            # of a browser, a token or single-use ticket whose token holds ``read``
            # or more, and a limit of open streams per token; a socket is closed
            # once its token or session ends (``serve.stream_auth``). Those routes
            # are `/topology/stream` (create_app, `--topology`) and the TV-5
            # router's `/api/tv5/ws` (passed to create_app by `nova serve` via
            # `extra_routers`); the `/{ws_path:path}` catch-all closes every other
            # socket with 1011. tests/serve/test_websocket_routes_require_token.py
            # pins that every mounted WebSocket route rejects a missing or wrong token.
            return

        from novafabric._route_params import plain_template

        route = scope.get("route")
        path = getattr(route, "path", None)
        if path is not None:
            path = plain_template(path)
        method = str(scope.get("method", "")).upper()

        candidate = extract_bearer(authorization) or t
        resolved = resolve_scope(candidate, server_token=server_token) if candidate else None
        subject, held = resolved if resolved is not None else (ANONYMOUS_SUBJECT, None)

        if path is None:
            # No matched route means no classification is possible. Nothing
            # should reach a dependency without one, so this is a "cannot
            # happen" — which is exactly the branch that must fail closed
            # rather than fall through to allow, for every caller (D3).
            _audit_denial(
                subject=subject,
                method=method,
                path="<unmatched>",
                required=None,
                held=held,
                identity_source=identity_source_for(subject),
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="unclassified route"
            )

        required = effective_scope(method, path, scope.get("path_params") or {})

        if required is Scope.public:
            return

        if required is not None and resolved is None:
            # A classified route, and no credential we recognise. Defer: the
            # route's own auth dependency owns the 401 (AC6). An *unclassified*
            # route does not get this courtesy: it falls through to the D3
            # denial below, because it may have no auth dependency at all.
            return

        if required is not None and held is not None and satisfies(held, required):
            # Routes that gate a capability *inside* the handler (caller-supplied
            # Rego on /api/policy/check) read this through require_held_scope.
            connection.state.nova_authz = HeldCredential(subject=subject, scope=held)
            return

        _audit_denial(
            subject=subject,
            method=method,
            path=path,
            required=required,
            held=held,
            identity_source=identity_source_for(subject),
        )
        if required is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"route {method} {path} has no authorization classification and is "
                    "denied (ADR-0228 D3); add it to serve.authz.ROUTE_SCOPES"
                ),
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"scope '{required.value}' required for {method} {path}; "
                + (
                    f"credential holds '{held.value}'"
                    if held is not None
                    else "credential holds no recognised scope"
                )
            ),
        )

    # ``from __future__ import annotations`` (PEP 563) stores every annotation
    # as a string, and FastAPI resolves those against the *defining module's*
    # globals. ``HTTPConnection`` is imported inside this factory, so it is not in
    # ``authz``'s globals and FastAPI cannot resolve the name — it falls back to
    # treating ``connection`` as a required query parameter and every route answers
    # 422. Binding the real class here is the fix; the fastapi import stays lazy
    # because ``fastapi`` is the ``[serve]`` extra, not a core dependency, and
    # ``token_store`` imports this module for scope validation.
    enforce_scope.__annotations__["connection"] = HTTPConnection

    return enforce_scope
