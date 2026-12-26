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
"""Tenancy posture for the ``nova serve`` read path — ADR-0229, first slice.

ADR-0228 answers *what may I do*. This module answers *to whose data*. Neither
substitutes for the other, and `serve` had **neither**: `grep -rn "tenant"` over
`src/novafabric/serve/` returned exactly one line, a literal ``tenant="default"``.

The hard part is not the scoping call. It is that **the dashboard does not read
one store.** It reads many, and they do not share a tenancy model. A design that
pretended one ``begin_tenant_context()`` scoped the dashboard would be wrong in a
way that looks right in every single-tenant test — the failure mode ADR-0229
names in its own Context, and one this repository keeps producing.

So each store declares a class (D1), the declaration is **asserted against the
store's actual schema** rather than against itself, and a deployment that cannot
be scoped is refused rather than silently served.

## What the measurement found, and where the ADR was wrong

ADR-0229's Context says of the seven stores that *"only the last of these has a
tenancy model at all"*. Re-derived 2026-09-06, that **undercounts by three**:

* ``cost.clickhouse_store`` carries a real ``tenant_id`` column, in the table DDL
  and in the ``ORDER BY`` key.
* ``object_capsule_store`` puts the tenant in the object key itself —
  ``capsules/<tenant>/<sha256[0:4]>/<sha256>/data.zst`` — and
  ``trust.tenant_keys.tenant_from_object_key`` reads it back.
* ``evidence_fabric.duckdb_accumulator`` carries a ``tenant`` column, which the
  ADR does credit elsewhere but not in that sentence.

The same measurement produced a **near-miss in the other direction**, and it is
the reason :data:`STORE_TENANCY` records *evidence* rather than a verdict:
``object_capsule_store`` mentions "tenant" fourteen times, and thirteen of those
are ADR-0243 per-tenant **KEKs** — tenancy of *key material*, not of query
results. Grepping for the word would have classified it ``aware`` for entirely
the wrong reason. A store is ``aware`` when it can answer *"show me only tenant
X's rows"*, and nothing else counts.

## What the store guard does not see

``tests/serve/test_tenancy_store_guard.py`` finds stores by the SQL tables they
create, and by the names of files and folders under the NovaFabric home and of the
variables that move them. It does not find a folder under the capsule directory
(``ingest_spool`` is one), a route that reads a declared place in a new way, or a
read of objects: those are declared here by hand (``object_store_files`` is one),
and an ``aware`` store does not make every route over its data scoped.

Not declared, because they are not stores that answer with a caller's data: state that
a caller reaches only with its own secret (browser sessions, single-use tickets, SAML
request ids), throttle and quota counters, and the settings files and keys that an
operator writes and the routes only read.

## Why this slice refuses at startup instead of per endpoint

ADR-0229 D2 specifies a **503 per endpoint** whose only backing store is
tenant-unsafe. Implemented literally today, that would return 503 for the 18
``/api/kg/*`` and 9 ``/api/lineage*`` routes — and go on serving ``/api/runs``,
the dashboard's highest-traffic surface, from ``registry.runs_cache``, which is
**also unsafe**. The operator would see some panels honestly refuse and conclude
the rest were scoped. That is the precise illusion D2 exists to prevent.

So the refusal is raised to the deployment: multi-tenant mode is **opt-in and
refused while any declared store is unsafe**, naming them. Per-endpoint 503
becomes correct — and ships — once ``runs_cache`` is resolved (ADR-0229 OQ-1).
This is a deviation from D2 as written, recorded in the ADR's implementation
status rather than left for a reader to discover.

The declarations also cover the stores that only ``nova server`` routes use. It
does not read the variable and is single-tenant; declaring them keeps the answer
to "what would have to change" in one place.
"""

from __future__ import annotations

import enum
import os
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, TypedDict

__all__ = [
    "ENV_TENANCY_MODE",
    "StorePosture",
    "TenancyPosture",
    "STORE_TENANCY",
    "MultiTenancyUnavailableError",
    "StoreTenancy",
    "TenancyClass",
    "TenancyMode",
    "assert_multi_tenant_ready",
    "blocking_stores",
    "select_tenant",
    "tenancy_mode",
    "tenancy_posture",
]

#: Opt-in switch. Absent or ``single`` keeps today's behaviour exactly.
ENV_TENANCY_MODE: Final[str] = "NOVAFABRIC_SERVE_TENANCY"


class TenancyMode(str, enum.Enum):
    single = "single"
    multi = "multi"


class TenancyClass(str, enum.Enum):
    """What a store can be asked about tenancy.

    Deliberately three values, not a boolean. ``agnostic`` and ``unsafe`` both
    mean "does not filter by tenant" and have opposite safety consequences: one
    is isolated by the deployment or holds nothing of any caller, the other is a
    cross-tenant read waiting to happen. Collapsing them is how the second gets
    mistaken for the first.
    """

    aware = "aware"
    agnostic = "agnostic"
    unsafe = "unsafe"


@dataclass(frozen=True)
class StoreTenancy:
    """One store's declared tenancy, plus the evidence a test can re-check.

    ``evidence`` is not documentation. ``tests/serve/test_tenancy_registry.py``
    reads the named module and asserts the claim holds — an ``aware`` store must
    really carry its discriminator, and an ``unsafe`` store must really carry
    none. ADR-0229's own Consequences name declaration drift as the risk, so a
    test that only read this table back would be vacuous.
    """

    module: str
    tenancy: TenancyClass
    #: The literal token that carries the tenant in the store's schema or key
    #: format. ``None`` for agnostic/unsafe stores, which have none by definition.
    discriminator: str | None
    evidence: str
    #: Machine-readable reason, surfaced to operators. Required for ``unsafe``.
    reason: str | None = None


def _no_tenant_field(module: str, evidence: str, answer: str) -> StoreTenancy:
    """An ``unsafe`` declaration for a store whose records name no tenant."""
    return StoreTenancy(
        module=module,
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence=evidence,
        reason=f"no tenant field, so {answer} would span every tenant",
    )


STORE_TENANCY: Final[dict[str, StoreTenancy]] = {
    "metadata_store": StoreTenancy(
        module="novafabric.metadata_store.rls",
        tenancy=TenancyClass.aware,
        discriminator="TENANT_SCOPED_TABLES",
        evidence=(
            "rls.py declares TENANT_SCOPED_TABLES and the canonical policy qual; "
            "MetadataStore.begin_tenant_context() is on the abstract interface"
        ),
    ),
    "evidence_fabric": StoreTenancy(
        module="novafabric.evidence_fabric.duckdb_accumulator",
        tenancy=TenancyClass.aware,
        discriminator="tenant",
        evidence="capsule_events DDL carries a `tenant TEXT NOT NULL` column",
    ),
    "cost_store": StoreTenancy(
        module="novafabric.cost.clickhouse_store",
        tenancy=TenancyClass.aware,
        discriminator="tenant_id",
        evidence="cost_events DDL carries tenant_id and orders by it",
    ),
    "object_capsule_store": StoreTenancy(
        module="novafabric.object_capsule_store.cas",
        tenancy=TenancyClass.aware,
        discriminator="capsules/{tenant}",
        evidence=(
            "the object key is capsules/<tenant>/<sha256[0:4]>/<sha256>/data.zst, "
            "read back by trust.tenant_keys.tenant_from_object_key. NOT the "
            "ADR-0243 per-tenant KEKs, which are key material and scope nothing"
        ),
    ),
    # The storage routes do not read the per-tenant chain under that key format.
    "object_store_files": StoreTenancy(
        module="novafabric.serve.object_store_view",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence=(
            "the whole _capsule_log/ of the configured object store, and *.chunk files "
            "at the top of the object store folder"
        ),
        reason=(
            "/api/storage/manifest-chain lists every tenant's chain in the configured "
            "object store, /api/storage/stats reads the object store folder without a "
            "tenant, and /api/admin/rebuild-metadata-db reads the key prefix the caller "
            "sends (every tenant when empty), so they would span every tenant"
        ),
    ),
    "capsule_dir": _no_tenant_field(
        "novafabric.serve.capsule_loader",
        "one --capsule-dir folder of capsules, listed whole",
        "/api/runs/{run_id}",
    ),
    "runs_cache": StoreTenancy(
        module="novafabric.registry.runs_cache",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="no tenant column anywhere in the runs-index schema",
        reason=(
            "the runs index has no tenant column, so /api/runs and every list "
            "built on it would return rows from every tenant (ADR-0229 OQ-1)"
        ),
    ),
    "knowledge_graph": StoreTenancy(
        module="novafabric.kg.store",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="KuzuDB node/edge schema carries no tenant property",
        reason=(
            "KuzuDB has no RLS analogue and the graph schema carries no tenant "
            "property; a tenancy model for it needs its own ADR (ADR-0229 OQ-2)"
        ),
    ),
    "lineage_store": StoreTenancy(
        module="novafabric.lineage._store",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="lineage_nodes and lineage_edges DDL carry no tenant column",
        reason=(
            "the SQLite lineage schema carries no tenant column, so provenance "
            "and blast-radius answers would span tenants"
        ),
    ),
    "audit_log": _no_tenant_field(
        "novafabric.audit._log",
        "the hash-chained entries carry actor, resource and details",
        "the alert rows of /api/alerts/recent and the alert digest",
    ),
    "events_log": _no_tenant_field(
        "novafabric.events.sinks",
        "events.jsonl takes one event per line, whichever run raised it",
        "the emitted events of /api/alerts/recent and the alert digest",
    ),
    "dashboard_audit_log": _no_tenant_field(
        "novafabric.serve.audit",
        "one JSONL file of dashboard actions",
        "/api/audit",
    ),
    "issued_tokens": _no_tenant_field(
        "novafabric.serve.token_store",
        "tokens.jsonl records hold a label, a fingerprint and a scope",
        "the token list of /api/admin/tokens",
    ),
    "asset_registry": _no_tenant_field(
        "novafabric.registry.store",
        "the assets table has no tenant column",
        "/api/assets",
    ),
    "asset_labels": _no_tenant_field(
        "novafabric.registry.labels",
        "the asset_label_history table has no tenant column",
        "the label operations of /api/console/read",
    ),
    "protected_labels": _no_tenant_field(
        "novafabric.registry.protected_labels",
        "the protection and pending-move tables have no tenant column",
        "/api/console/read/label-status",
    ),
    "annotation_queues": _no_tenant_field(
        "novafabric.eval.annotation_store",
        "the annotation_queues and annotation_items tables have no tenant column",
        "/api/console/read/annotate-queue-list",
    ),
    "score_configs": _no_tenant_field(
        "novafabric.eval.score_config_catalog",
        "the score_configs table has no tenant column",
        "/api/console/read/eval-score-config-list",
    ),
    "eval_cards": _no_tenant_field(
        "novafabric.eval.registry",
        "the eval_cards table has no tenant column",
        "the eval card operations of /api/console/read",
    ),
    "price_catalog": _no_tenant_field(
        "novafabric.cost.pricing_catalog",
        "one user file and one project file, for every caller",
        "the prices of /api/cost/pricing and /api/console/read/pricing-show",
    ),
    "server_config": StoreTenancy(
        module="novafabric.mcp.servercard",
        tenancy=TenancyClass.agnostic,
        discriminator=None,
        evidence="/api/console/read/mcp-card-show answers the auth type and issuer of the "
        "deployment from server.yaml, and nothing of any caller",
    ),
    "sessions": _no_tenant_field(
        "novafabric.session.manifest",
        "one directory of session manifests, listed whole",
        "/api/console/read/session-list and session-show",
    ),
    "experiment_store": _no_tenant_field(
        "novafabric.eval.experiment",
        "one directory of experiment records, listed whole",
        "/api/console/read/experiment-list",
    ),
    "incident_store": _no_tenant_field(
        "novafabric.compliance.incident.store",
        "the incidents table has no tenant column",
        "/api/incidents",
    ),
    "hold_ledger": _no_tenant_field(
        "novafabric.retention.holds",
        "a hold names a registry, a reason and an actor",
        "/api/holds",
    ),
    "erasure_queue": _no_tenant_field(
        "novafabric.pii.erasure_queue",
        "the erasure_requests table has no tenant column",
        "/api/compliance/erasure/status",
    ),
    "redaction_subject_index": _no_tenant_field(
        "novafabric.compliance.pii.index",
        "the redaction_subject_idx table has no tenant column",
        "/api/compliance/subject-proof",
    ),
    "tool_permission_index": _no_tenant_field(
        "novafabric.compliance.tool_permission.index",
        "the tool_permission_idx table has no tenant column",
        "/api/runs/{run_id}/tool-permission-events",
    ),
    "kg_review_queue": _no_tenant_field(
        "novafabric.kg.review_queue",
        "the entity_review_queue table has no tenant column",
        "/api/kg/entity-queue",
    ),
    "kg_alias_table": _no_tenant_field(
        "novafabric.kg.alias_resolver",
        "the alias_table table has no tenant column",
        "/api/kg/aliases",
    ),
    "saved_views": _no_tenant_field(
        "novafabric.views.store",
        "plain files in one views directory",
        "/api/views",
    ),
    "dashboards": _no_tenant_field(
        "novafabric.dashboards._store",
        "plain files in one dashboards directory",
        "/api/dashboards",
    ),
    "topology_store": _no_tenant_field(
        "novafabric.serve.topology.cluster_store",
        "the cluster, node and edge tables have no tenant column",
        "the topology views",
    ),
    "score_store": _no_tenant_field(
        "novafabric.eval.score_store",
        "score files are keyed by run id and seal id",
        "the score rows of /api/query",
    ),
    "evidence_bundle_dir": _no_tenant_field(
        "novafabric._paths",
        "one folder of bundle files, listed whole",
        "/api/evidence",
    ),
    "promotion_bundle_store": _no_tenant_field(
        "novafabric.promote.bundle_store",
        "proposal and approval files are keyed by capsule id",
        "/api/seal/{capsule_id}/proposals",
    ),
    "sigstore_bundle_store": _no_tenant_field(
        "novafabric.trust.novaseal.sigstore_signer",
        "bundle files are keyed by capsule id",
        "/api/seal/sigstore/verify",
    ),
    "role_assignments": _no_tenant_field(
        "novafabric.server.rbac_store",
        "role_assignments rows hold a subject and a role",
        "the role list of /api/admin/roles",
    ),
    "content_index": _no_tenant_field(
        "novafabric.query.content_index",
        "the capsule_docs table and its search index have no tenant column",
        "/api/runs/search",
    ),
    "query_row_cache": _no_tenant_field(
        "novafabric.query.cache",
        "the row cache is keyed by capsule",
        "the rows of /api/query",
    ),
    "backup_sets": _no_tenant_field(
        "novafabric.backup.inventory",
        "one NOVA_BACKUP_DIR folder of archives, listed whole",
        "/api/infra/backups",
    ),
    "ratchet_state": _no_tenant_field(
        "novafabric.trust.novaseal.ratchet",
        "one state file per node id and one epoch registry",
        "/api/seal/ratchet/status",
    ),
    "seal_log": _no_tenant_field(
        "novafabric.trust.novaseal.merkle",
        "one Merkle log takes the leaf of every sealed capsule",
        "/api/seal/log/verify",
    ),
    "kg_ingest_tracker": _no_tenant_field(
        "novafabric.kg.ingest_tracker",
        "the ingest_state and left_out tables are keyed by capsule path",
        "the left-out capsules of /api/kg/status",
    ),
    "replay_results": _no_tenant_field(
        "novafabric.serve.routers.replay_workspace",
        "one replays folder, read by replay id",
        "the recorded replays of /api/runs/{run_id}/replayability",
    ),
    "worm_locks": _no_tenant_field(
        "novafabric.storage._local_worm",
        "the worm_capsules table is keyed by capsule id",
        "the WORM check of a run delete",
    ),
    "retention_policy": _no_tenant_field(
        "novafabric.storage._retention",
        "a retention-policy.yaml names a registry, which is not a tenant",
        "/api/console/read/retention-plan",
    ),
    "topology_snapshots": _no_tenant_field(
        "novafabric.serve.topology.snapshot_store_3d",
        "one folder of snapshot files, named by time window",
        "/api/tv5/snapshot/{window_id}",
    ),
    "export_dir": StoreTenancy(
        module="novafabric.serve.paths",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="$NOVAFABRIC_HOME/exports is a write root and a read root of every request",
        reason=(
            "one exports folder takes the files that routes write under names the caller "
            "chooses, so one tenant could overwrite or read another's export"
        ),
    ),
    # No route reads these records; every sender writes into the same files.
    "otlp_log_store": StoreTenancy(
        module="novafabric.otel.logs_ingest",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="the log files are named by run id, trace id or day",
        reason=(
            "records from every sender to /api/otlp/v1/logs go into files named by run id, "
            "trace id or day, so tenants would share a file"
        ),
    ),
    # Holds nothing of a caller, so there is nothing to separate.
    "tsa_nonce_store": StoreTenancy(
        module="novafabric.trust.novaseal.nonce_store",
        tenancy=TenancyClass.agnostic,
        discriminator=None,
        evidence="the nonces table holds a random number and the time it was seen",
    ),
    "collector_health": StoreTenancy(
        module="novafabric._paths",
        tenancy=TenancyClass.agnostic,
        discriminator=None,
        evidence=(
            "/api/infra/collector answers process figures of the whole deployment from the "
            "health file, and no run, capsule or caller"
        ),
    ),
    # Read or written by `nova server` routes only.
    "s3_capsule_store": _no_tenant_field(
        "novafabric.server.s3_capsule_store",
        "object keys are built from the run id",
        "the /v0/capsules routes",
    ),
    "workspace_store": _no_tenant_field(
        "novafabric.server.workspace_store",
        "the organization, workspace, membership and service account tables; a "
        "workspace is a scope and not a security boundary",
        "/v0/orgs and /v0/workspaces",
    ),
    "scim_store": _no_tenant_field(
        "novafabric.server.scim_store",
        "the SCIM user and group tables have no tenant column",
        "/scim/v2/Users and /scim/v2/Groups",
    ),
    "offline_token_audit": _no_tenant_field(
        "novafabric.server.offline_tokens",
        "token_audit rows hold a subject and roles",
        "the token records behind /v0/service-accounts",
    ),
    "token_revocations": _no_tenant_field(
        "novafabric.server.offline_revocations",
        "a revocation names a token id",
        "the list that /v0/admin/offline-tokens revocations go into",
    ),
    "otlp_resend_index": StoreTenancy(
        module="novafabric.serve.otlp_resend",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="the requests table is keyed by a digest that covers the credential",
        reason=(
            "rows name no tenant, and a repeated request is recognised by its credential, "
            "so tenants that share one would share the capsules of /api/otlp/v1/traces"
        ),
    ),
    # These have a column that could look like scoping. No route filters any of
    # them by tenant, so it is the reason and not a discriminator.
    "api_key_store": StoreTenancy(
        module="novafabric.server.api_keys",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="api_keys has a workspace column; the serve routes list every workspace",
        reason=(
            "keys carry a workspace, which nova serve does not filter on, so "
            "/api/admin/api-keys and the key inventory report would list every tenant's keys"
        ),
    ),
    "promotion_policy_store": StoreTenancy(
        module="novafabric.promote.policy_store",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="promote_policy has a namespace column, chosen by the caller if at all",
        reason=(
            "rows carry a namespace, which nova serve does not filter on by tenant, "
            "so /api/policy/list would return every tenant's policies"
        ),
    ),
    "dek_store": StoreTenancy(
        module="novafabric.pii.dek.store",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="data_subject_deks has a tenant_id column; its primary key is subject_id",
        reason=(
            "keys carry a tenant_id that no lookup or erasure reads by, so tenants share "
            "the key of a subject id and /api/compliance/pii/erase would destroy it for all"
        ),
    ),
    "replay_jobs": StoreTenancy(
        module="novafabric.jobs.store",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="jobs has a tenant_id column; the replay routes never set or read it",
        reason=(
            "jobs carry a tenant_id that the replay routes never set or filter on, "
            "so /v0/replays and /api/console/read/jobs-list would answer with any tenant's job"
        ),
    ),
    "webhook_store": StoreTenancy(
        module="novafabric.server.webhooks",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="webhooks has a workspace column; deliveries hold the event payload",
        reason=(
            "subscriptions carry a workspace, which is not a tenant, so /v0/webhooks "
            "and its delivery payloads would span tenants"
        ),
    ),
    "usage_ledger": StoreTenancy(
        module="novafabric.server.usage",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="the usage tables are keyed by org and workspace",
        reason=(
            "rows are keyed by org and workspace, neither of which is a tenant, "
            "so /v0/usage cannot answer for one tenant alone"
        ),
    ),
    "server_capsule_store": _no_tenant_field(
        "novafabric.server.capsule_store",
        "one directory per run under the capsule root of nova server",
        "the /v0/capsules routes on the filesystem store",
    ),
    "capsule_tombstones": StoreTenancy(
        module="novafabric.server.capsule_delete",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence=(
            "the .deleting folders are chosen from the capsule directory alone and hold "
            "whole capsules while a delete runs"
        ),
        reason=(
            "one tombstone folder takes the capsules of every delete, whatever tenant the "
            "caller belongs to, so it would hold every tenant's capsules together"
        ),
    ),
    "ingest_spool": StoreTenancy(
        module="novafabric.server.ingest",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="one .ingest-tmp folder under the capsule directory takes every upload",
        reason=(
            "one spool folder takes the capsules being uploaded, whoever sends them, so it "
            "would hold every tenant's uploads together"
        ),
    ),
    "erasure_receipts": _no_tenant_field(
        "novafabric.pii.erasure_queue",
        "one evidence/erasure folder of receipt files, named by request id",
        "the receipts that /api/compliance/erasure/request writes",
    ),
    "metadata_run_delete": StoreTenancy(
        module="novafabric.metadata_store.sqlite",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="remove_run_rows deletes the rows of a run id for every tenant",
        reason=(
            "the store has a tenant column that a local run delete does not select by, so "
            "one tenant's delete would remove every tenant's rows of that run id"
        ),
    ),
    "cost_summary_read": StoreTenancy(
        module="novafabric.serve.app",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="the cost_events query of the summary route selects by run id alone",
        reason=(
            "cost_events has a tenant_id column that /api/runs/cost-summary does not "
            "filter on, so it would answer the tokens and cost of any tenant's run"
        ),
    ),
    "kuzu_lineage": _no_tenant_field(
        "novafabric.lineage._kuzu_erase",
        "the lineage files that nova lineage consume writes, apart from the graph store",
        "the lineage removal of a run delete",
    ),
    "postgres_lineage": _no_tenant_field(
        "novafabric.lineage._postgres_erase",
        "the lineage tables of a PostgreSQL registry, matched by run id",
        "the lineage removal of a run delete",
    ),
    "janusgraph_lineage": _no_tenant_field(
        "novafabric.lineage._janusgraph_erase",
        "the lineage graph at NOVA_JANUSGRAPH_URL, matched by run id",
        "the lineage removal of a run delete",
    ),
    "event_spool": StoreTenancy(
        module="novafabric.capture.spool_sink",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="events carry a tenant_id; the folder they are in is one for every run",
        reason=(
            "events carry a tenant_id that a delete or erasure does not read by, so it "
            "would report one tenant's spooled events to another"
        ),
    ),
    "bypass_notify_file": _no_tenant_field(
        "novafabric.promote.bypass_notify",
        "NOVA_BYPASS_NOTIFY_FILE takes one line per bypass, whoever made it",
        "the file that /api/seal/{capsule_id}/bypass appends to",
    ),
    # Held in the memory of one server process, and read by every caller of it.
    "evidence_export_records": _no_tenant_field(
        "novafabric.server.routes.evidence",
        "one table of bundle records, looked up by bundle id without an owner",
        "/v0/evidence/{bundle_id} and its download",
    ),
    "replay_events": _no_tenant_field(
        "novafabric.server.routes.replays",
        "one table of progress events, keyed by job id",
        "/v0/replays/{replay_id}/events",
    ),
    "device_codes": _no_tenant_field(
        "novafabric.server.routes.auth",
        "one table of pending sign-ins, each with a subject and roles once approved",
        "the /v0/auth/device routes",
    ),
    "webhook_delivery_queue": _no_tenant_field(
        "novafabric.server.webhook_dispatch",
        "one queue and retry list of event payloads for all subscriptions",
        "the deliveries of /v0/webhooks",
    ),
    # Keys that the routes create on first use. One of each serves every caller.
    "signing_keys": StoreTenancy(
        module="novafabric.evidence.signing",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="one signing key in $NOVAFABRIC_HOME/keys for the whole deployment",
        reason=(
            "one key signs the evidence of every caller, so a signature could not say "
            "which tenant a bundle belongs to"
        ),
    ),
    "content_digest_key": StoreTenancy(
        module="novafabric.capture.content_digest",
        tenancy=TenancyClass.unsafe,
        discriminator=None,
        evidence="one content-digest.key keys the content digests of every sender",
        reason=(
            "one key digests the content of every sender to the OTLP routes, so equal "
            "content of two tenants would give equal digests"
        ),
    ),
}


class MultiTenancyUnavailableError(RuntimeError):
    """Raised when multi-tenant mode is requested and cannot be honoured.

    Carries the blocking stores so the message an operator sees names what to
    fix, rather than asserting a posture they cannot act on.
    """

    def __init__(self, blocking: Iterable[str]) -> None:
        self.blocking = tuple(blocking)
        details = "\n".join(
            f"  - {name}: {STORE_TENANCY[name].reason}" for name in self.blocking
        )
        super().__init__(
            f"{ENV_TENANCY_MODE}=multi was requested, but {len(self.blocking)} store(s) "
            f"behind the serve and server routes cannot answer a tenant-scoped "
            f"question:\n{details}\n"
            "Serving anyway would return one tenant's evidence to another. "
            "Unset the variable to run single-tenant. `nova server` (multi-user REST "
            "API) is single-tenant today too: run a separate deployment for each tenant."
        )


def tenancy_mode(env: dict[str, str] | None = None) -> TenancyMode:
    """Resolve the configured mode. Anything but ``multi`` is ``single``.

    Unknown values fall back to ``single`` rather than raising: this is read at
    startup, and the safe reading of a typo is the restrictive mode that is also
    today's behaviour.
    """
    raw = (env or dict(os.environ)).get(ENV_TENANCY_MODE, "").strip().lower()
    return TenancyMode.multi if raw == TenancyMode.multi.value else TenancyMode.single


def blocking_stores() -> tuple[str, ...]:
    """Declared stores that cannot answer a tenant-scoped question, sorted."""
    return tuple(
        sorted(
            name
            for name, decl in STORE_TENANCY.items()
            if decl.tenancy is TenancyClass.unsafe
        )
    )


def assert_multi_tenant_ready(env: dict[str, str] | None = None) -> None:
    """Refuse to run multi-tenant while any declared store is unsafe (D2).

    A no-op in single-tenant mode, which is the default and the only mode a
    laptop ever sees.
    """
    if tenancy_mode(env) is not TenancyMode.multi:
        return
    blocking = blocking_stores()
    if blocking:
        raise MultiTenancyUnavailableError(blocking)


def select_tenant(requested: str | None, authorized: frozenset[str] | None) -> str | None:
    """Narrow within a credential's tenant set — never widen it (D4).

    *authorized* is the set carried by the ADR-0228 credential; ``None`` means
    the credential is not tenant-bound, which is the single-tenant default.

    The distinction this function exists to hold is the whole security boundary:
    a request may **select** among tenants it was already granted, and may never
    **specify** the set. An attacker-supplied ``?tenant=`` is not an access
    control mechanism, so a selector outside the authorized set is refused —
    not silently ignored, which would leave the caller believing they had
    narrowed when they had not.
    """
    if authorized is None:
        return requested
    if not authorized:
        raise PermissionError("credential carries an empty tenant set; no tenant is selectable")
    if requested is None:
        return next(iter(sorted(authorized))) if len(authorized) == 1 else None
    if requested not in authorized:
        raise PermissionError(
            f"tenant {requested!r} is not in this credential's authorized set; "
            "a selector may narrow within the set, never widen it"
        )
    return requested


class StorePosture(TypedDict):
    tenancy: str
    discriminator: str | None
    reason: str | None


class TenancyPosture(TypedDict):
    """Typed so callers can index it without narrowing.

    The first version returned ``dict[str, object]`` and mypy rejected
    ``", ".join(posture["blocking"])`` at the one call site — correctly: an
    untyped bag pushes the type error to every consumer instead of fixing it
    once at the source.
    """

    mode: str
    multi_tenant_ready: bool
    stores: dict[str, StorePosture]
    blocking: list[str]


def tenancy_posture(env: dict[str, str] | None = None) -> TenancyPosture:
    """Machine-readable posture, for `/api/doctor` and operator tooling.

    Reported in single-tenant mode too, on purpose. There the unsafe stores
    are harmless and invisible; publishing them anyway is what turns
    "the KG has no tenancy model" from an unknown into something an operator
    can read before they try to deploy multi-tenant.
    """
    mode = tenancy_mode(env)
    return TenancyPosture(
        mode=mode.value,
        multi_tenant_ready=not blocking_stores(),
        stores={
            name: StorePosture(
                tenancy=decl.tenancy.value,
                discriminator=decl.discriminator,
                reason=decl.reason,
            )
            for name, decl in sorted(STORE_TENANCY.items())
        },
        blocking=list(blocking_stores()),
    )
