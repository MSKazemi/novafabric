# Deployment topologies: local → server → cluster

[Architecture, as built](README.md) › Deployment topologies

> Verified against code on 2026-11-27; server, object storage and collector statements were updated on 2026-12-24, and the local dashboard row and diagram on 2026-12-25.

> **Local-first now. Distributed-ready always. Cluster-scale later.**

All three tiers read and write the same Run Capsule format. Moving up a tier is a
deployment change, not a data migration. Each tier has a different maturity
today, and every component below carries its own label.

![Local, server and cluster-scale topologies with maturity labels](../assets/architecture/topology.svg)

```mermaid
flowchart LR
    subgraph L["Local · works today"]
        LC["nova capture"] --> LD[("capsules/&lt;ULID&gt;/")]
        LD --> LR[("registry.db<br/>SQLite WAL")]
        LS["nova serve<br/>(experimental)"] --> LD
    end
    subgraph S["Server · experimental"]
        SV["nova server start<br/>FastAPI /v0"] --> SM[("registry.db<br/>SQLite")]
        SV -. "schema check only today" .-> SP2[("Postgres<br/>opt-in")]
        SV --> SC[("capsule store<br/>directory, or S3 opt-in")]
        SV -. "mocked replay: off by default" .-> SB["sandboxed command"]
    end
    subgraph C["Cluster-scale · experimental, partial"]
        CN["compute node<br/>nova capture --emit-spool"] --> SP[("node spool")]
        SP --> FW["novafabric-spool-forwarder"] --> NATS[["NATS JetStream<br/>NOVA_EVIDENCE"]]
        NATS --> CO["evidence fabric consumer"]
        NATS -. "needs --subject · not proven" .-> LCO["lineage consumer"]
        HUB["HPC hub signing<br/>(future design)"]:::planned
    end
    LD -- "POST /v0/capsules" --> SV
    classDef planned stroke-dasharray: 5 5
```

## Local mode (works today)

This is the default and needs no setup beyond installing the package.

| Component | As built | Where |
|---|---|---|
| Capture | Runs in the workload's own process through the `sitecustomize` hook loader. No daemon is needed. | `capture/`, `runners/` |
| Home directory | `NOVAFABRIC_HOME`, default `~/.novafabric` | `_paths.py:nova_home` |
| Capsules | `$NOVAFABRIC_HOME/capsules/<ULID>/` (or `NOVAFABRIC_CAPSULE_DIR`) | `_paths.py:default_capsule_dir` |
| Registry and lineage index | `$NOVAFABRIC_HOME/registry.db`, SQLite in WAL mode (or `NOVAFABRIC_DB_PATH`) | `_paths.py:registry_db_path`, `registry/store.py` |
| Runners | `local` (default) works today; `docker`, `kubernetes`, `slurm`, `lsf` and `pbs` are experimental | `runners/_registry.py` |
| Warm capture daemon | Opt-in on Linux, to cut per-run startup time | experimental; see [warm-capture-daemon.md](../warm-capture-daemon.md) |
| Dashboard | `nova serve --experimental` binds to `127.0.0.1:4321`, requires a token or a signed-in browser session on every API route except the health probes, the sign-in routes and the API documentation, and is single-tenant | experimental; `serve/app.py`, see [dashboard.md](../dashboard.md) |

Local mode makes no network calls for core features. The one network
dependency is the RFC 3161 timestamp, and only when you opt in: a TSA is
contacted only if `tsa_url` or `tsa_urls` is configured (see
[Sealing and verification](sealing-and-verification.md#rfc-3161-timestamp)).

## Server mode (experimental)

`nova server start` (`cli/server.py`) runs uvicorn with the FastAPI app from
`server/app.py:create_app`. The API routes are under `/v0`; the exceptions are
`/health`, `/livez`, `/readyz`, `/metrics`, `/.well-known/mcp.json`,
`/openapi.json`, `/docs` and SCIM at `/scim/v2`. The default
bind is `127.0.0.1:7433`. `--workers N` runs several worker processes and requires
`--backend postgres`; with the SQLite metadata store it exits 2 (`cli/server.py`).

| Component | As built | Maturity |
|---|---|---|
| Authentication | API keys; offline Ed25519 service-account tokens when an offline key is configured (revocable); then OIDC/JWKS when configured, otherwise an auto-generated local bearer token. `--insecure-no-auth` is an explicit opt-out ([request guards](server-data-plane.md#before-a-route-runs)). | experimental |
| Authorization | RBAC, and API keys via `nova server api-key create / list / revoke / rotate` | experimental |
| Identity provisioning | SCIM, and SAML behind an opt-in | experimental / partial |
| Metadata store | SQLite (the `nova server start` default, `server/config.py:ServerConfig.backend`) or Postgres via `--backend postgres`; Postgres applies row-level security per transaction (`metadata_store/postgres.py`, `metadata_store/rls.py`). The packaged Compose file sets `postgres` (`deploy/docker/docker-compose.yml`). Whatever the backend, the `/v0` routes keep runs, assets, lineage and access data in the SQLite `registry.db`, which every worker writes (`server/deps.py:get_db_path`), and an upload adds no metadata-store row ([what is stored where](../ops/server-deployment.md#what-is-stored-where)) | experimental |
| Capsule bytes | A filesystem directory on the server (`server/deps.py:get_capsule_dir`), filled by `POST /v0/capsules` (`server/ingest.py`) or by indexing a directory. Opt-in: an S3-compatible bucket for upload, get, list, evidence export and seal verification (`server/s3_capsule_store.py`, [S3 capsule store](../ops/server-deployment.md#s3-capsule-store-experimental)) | experimental |
| Tenancy | **Single-tenant today.** The server refuses to start with more than one organization unless the operator explicitly accepts a shared capsule store (`server/config.py`). | experimental |
| Replay | `mocked` replay runs a capsule's recorded command on the server host: off by default, `admin` only, sandboxed ([server replay](server-data-plane.md#replay-on-the-server)) | experimental |
| Packaging | `deploy/docker/` (Compose defaults to `nova serve`; `NOVA_MODE=server` selects the API server) and `deploy/helm/novafabric` (Helm defaults to authenticated `server` mode). Also shipped: `deploy/ansible/` (server under systemd on one host), `deploy/iac/` (OpenTofu templates for one server host) and `deploy/docker/release/` (single-host Compose bundle) | experimental |

**Object storage.** `object_capsule_store/` implements an S3-compatible,
content-addressed capsule store with a write-once put protocol. Backends: S3,
MinIO, Ceph RGW, Azure Blob, GCS (`object_capsule_store/worm/gcs.py`, selectable
as `gcs` in `object_capsule_store/backend_router.py`), and an in-memory `local`
backend for tests. It is used today by backup, batch
export and import, rebuild, and the storage views of `nova serve`. It is **not**
wired into the server's capsule routes; the library is experimental. The server's opt-in
[S3 capsule store](../ops/server-deployment.md#s3-capsule-store-experimental) is
a separate, smaller module (`server/s3_capsule_store.py`).

## Cluster-scale (experimental, partial)

This tier is built on one invariant: **compute nodes never write to a database
or graph.** They append to a local spool, and something else ingests it.

| Hop | Component | As built | Maturity |
|---|---|---|---|
| 1 | `nova capture --emit-spool` | `capture/spool_sink.py:SpoolSink` writes Event Envelope v1 records (`schemas/event-envelope-v1/`) to the node spool. Opt-in. | experimental |
| 2 | Node spool | `$NOVAFABRIC_HOME/spool` (or `NOVAFABRIC_SPOOL_DIR`) on the Python side; the Go forwarder has no default and exits 2 without `--spool` or `NOVAFABRIC_SPOOL_DIR`. It uses the Go `libnovaspool` when present (segments, checkpoints, dead-letter queue), otherwise a pure-Python fallback (`collector_cffi/spool.py`). | experimental |
| 3 | `novafabric-spool-forwarder` (Go) | Drains the spool to the NATS JetStream stream `NOVA_EVIDENCE` on `nova.evidence.<run_id>` (`collector/cmd/novafabric-spool-forwarder/`) | experimental |
| 4 | Consumers | `nova lineage consume` writes lineage edges into Kuzu (`--kuzu-path`, `cli/lineage_consume.py`). Its default subject is `novafabric.lineage.>`, which nothing in NovaFabric publishes to: the operator supplies a publisher, and feeding it from `nova.evidence.>` is not proven end to end; the evidence-fabric NATS consumer feeds an accumulator, an in-memory DuckDB one unless another (such as ClickHouse) is passed in (`evidence_fabric/nats_consumer.py`) | experimental |
| — | Python collector app | `collector_app/app.py`: `POST /capsule` into an in-memory DuckDB accumulator, or ClickHouse when `NOVA_CLICKHOUSE_URL` is set; `GET /health`. With `NOVA_COLLECTOR_TOKEN` set, every upload needs it in `X-Nova-Token`; without it only a caller that looks local is served, so set it behind any proxy | experimental |
| — | `novafabric-verifier` (Go) | Offline check of NovaSeal Ed25519 batch signatures (`collector/cmd/novafabric-verifier/`) | experimental |
| — | OTel collector with the NovaSeal processor | A custom build via the OpenTelemetry Collector Builder (`collector/ocb/builder-config.yaml`) | experimental |
| — | HPC hub (central signing) | The binary exists in `collector/cmd/novafabric-hpc-hub/`, but it is a stub that exits with "not implemented"; the signing pipeline is not written. See `deploy/hpc/README.md`. | **future design** |
| — | Kubernetes collector manifests | `deploy/k8s/`. The collector image is not published. | **planned** |
| — | Writer lease with fencing tokens | `ha/lease.py` (Postgres and SQLite) | experimental primitive; automated failover is **planned** |
| — | Multi-cluster federation of capsules | — | **future design** |
| — | Cross-site lineage query federation | `lineage/federation/`: a coordinator app fanning queries out to per-site shard apps (`federation` extra); no `nova` command starts it. A site that times out, answers with a non-2xx status or a body that is not a shard answer makes the response `partial: true`; `max_depth` is 1-20 | experimental, library-level |

The cluster path does not feed the server today. Captured capsules reach a
server only through `POST /v0/capsules` or directory indexing. The spool, NATS
and consumer path builds query indexes alongside the capsules; building lineage
from it is not proven end to end.

For the step-by-step version with SLURM prolog and epilog scripts, see the
[cluster-scale tutorial](../tutorials/cluster-scale.md) and the
[operator guide](../operator-guide.md).

For the five **user-facing installation profiles** (Light, Desktop, Team,
Enterprise and Factory), the component-by-component installation matrix and
optional database inventory, see
[Installation options and software stack](../installation.md).
The profiles are deployment choices, not new software editions: Desktop is
Local plus an experimental dashboard, and Enterprise adds regulated controls
to the experimental Server tier.

## Choosing a tier

| You have | Use | Why |
|---|---|---|
| A laptop, a workstation or an HPC login node | Local | Nothing to run. Capsules are portable folders. |
| A team that wants one place to browse and share capsules | Server (experimental), single tenant | Shared index, authentication, API keys |
| Many nodes producing runs at once | Local capture on each node, plus the spool and forwarder (experimental) | Keeps the hot path free of databases. Indexes are built off-node. |

## Read next

- [Operator guide](../operator-guide.md)
- [For platform teams](../for-platform-teams.md)
- [Architecture overview › Deployment modes](../architecture.md#deployment-modes)
