# The lineage graph

[Architecture, as built](README.md) › Lineage graph

> Verified against code on 2026-11-27.

Lineage answers two questions:

- **Provenance:** what did this run or artifact depend on?
- **Blast radius:** what depends on this asset?

Each capsule carries its own edges in `lineage.jsonl`. The graph you query is an
index built from those files, so the capture-written edges can always be rebuilt
from the capsules. One exception: registering an asset with declared dependencies
writes `depends_on` edges straight into the index under a synthetic run id
`reg:<name@version>` (`registry/service.py:_record_declared_deps`). No capsule
holds those edges, so a rebuild from capsules does not bring them back.

**Maturity:** the SQLite store and the `nova lineage` queries work today. The
at-scale backends are experimental (see below).

![Lineage nodes, edges, and the provenance / blast-radius traversals](../assets/architecture/lineage-graph.svg)

```mermaid
flowchart LR
    A["asset<br/>summarizer@v3"]
    R["run A<br/>(capture)"]
    R2["run B<br/>(replay_of A)"]
    O1["artifact<br/>media blob listed in<br/>capsule.yaml outputs"]
    R -- "consumed · observed" --> A
    O1 -- "produced_by · inferred" --> R
    R2 -- "replayed_from · declared" --> R
```

## How edges are written

`lineage/_writer.py:LineageWriter` runs during capsule finalization
(`capture/finalize.py`, shared by `nova capture`, the framework adapters, the
`@agent` decorator and OTLP trace ingest), after
`capsule.yaml` exists and before the evidence digests are taken, so
`lineage.jsonl` is covered by the seal. It emits three edge types:

| Edge | Direction | Source of truth | Confidence |
|---|---|---|---|
| `consumed` | run → asset | each record in `assets.jsonl` (with `status_at_consumption` when recorded) | `observed` |
| `produced_by` | artifact → run | the `outputs` list in `capsule.yaml` — for `nova capture` that list holds only captured media blobs (not stdout or the workload's own files); adapter and OTLP capsules leave it empty | `inferred` |
| `produced_by` | artifact → run | a `produced.jsonl` file in the capsule, if present (the reader exists; no NovaFabric API writes this file today) | `declared` |
| `replayed_from` | run → original run | `replay_of_run_id` in `capsule.yaml` | `declared` |

The packaged lineage-edge schema (`src/novafabric/schemas/lineage-edge.schema.json`,
which `nova lineage import` validates against) also allows `derived_from`,
`evaluated_by`, `attested_by` and `depends_on`, and node kinds `external` and
`attestation`, for producers other than the capture writer. `nova migrate`
appends one `migration_source` edge (run → the same run, `declared`) to the
capsule it converts: the endpoints carry the source and target
`schema_version`, and `facets` carry `from_schema_version` and
`source_capsule_sha256` (the SHA-256 of the original `capsule.yaml`), so the
original is identified by run id and digest, not by a filesystem path. (The repo-root
`schemas/lineage-edge.schema.json` is the v1.0 target and is not yet in force.)
`nova memory` derives `wrote_memory` / `read_memory` edges between runs and
memory keys **on demand** (`lineage/memory.py`); they are not stored in
`lineage.jsonl` or the lineage index. A namespaced memory node's ref is
`<namespace>:<key>`, with `%` and `:` in the namespace percent-escaped (`%25`, `%3A`), so
`("a:b", "c")` and `("a", "b:c")` are two nodes. A bare (unnamespaced) key is its own ref,
unescaped.

A second, typed vocabulary, `capsule/schema.py:EdgeType` (`contains`, `spawned`,
`delegated_to`, `member_of_session`, plus the two memory edges), belongs to the
parent/child and session tooling under `capsule/` (experimental). The store and the
`--edge-type` filters accept it (`lineage/_types.py:LINEAGE_EDGE_TYPES`), but it is
not in the in-force lineage-edge schema, so `nova lineage import` rejects those
edges.

**Node identity.** A node ID is the first 26 hex characters of
`SHA-256("kind:ref")` (`lineage/_types.py:node_id_for`). The same asset seen by
two runs is therefore the same node, with no coordination between writers.

## How the index is built

`lineage/_importer.py:index_capsule_lineage` reads a capsule's `lineage.jsonl`
and calls `LineageStore.replace_capsule_lineage`. That call replaces all rows for
that capsule, so re-indexing is idempotent. The store
(`lineage/_store.py:LineageStore`) keeps two tables, `lineage_nodes` and
`lineage_edges`, in the local SQLite registry database (`registry.db`,
WAL mode). `nova lineage import` re-indexes capsules after the fact.

## Traversals

`provenance`, `blast_radius` and `replay_chain` are recursive CTEs in
`lineage/_store.py`, bounded by depth and guarded against cycles. `time_travel`
is one hop from the CLI; `GET /api/lineage/time-travel/{ref}` walks `depth` hops
(default 5) upstream and downstream. The CLI warns, and the API sets
`truncated`, when a limit left results out.

| Query | CLI | Walks | Answers |
|---|---|---|---|
| `provenance` | `nova lineage provenance <ref>` | edges forward, source → target (artifact → run → asset) | What did this depend on? |
| `blast_radius` | `nova lineage blast-radius <ref>` | edges backward, target → source (asset ← run ← artifact) | What depends on this? |
| `replay_chain` | `nova lineage replay-chain <run>` | `replayed_from` edges, at most 100 hops | Which original run does this replay trace back to? |
| `time_travel` | `nova lineage time-travel <ref> --asof T` | the edges directly incident to the node that were recorded up to time T (one hop, at most 5000) | Which edges touched this node as of time T? |

Other `nova lineage` subcommands:

- **Interop** (works today): `export-prov` (W3C PROV) and `emit-openlineage`
  (OpenLineage events). OpenLineage events are also emitted at capture time when
  `OPENLINEAGE_URL` is set.
- **Analytics** (experimental): `metrics`, `root-cause` and `export-graph`
  (GraphML, GEXF or Cypher), plus `nova insights`.
- **Cluster ingestion** (experimental): `consume` reads capsule events from NATS
  and writes the lineage edges it derives into a Kuzu database, not the SQLite
  index (`lineage/consumer.py`, `--kuzu-path`, default `$NOVA_KUZU_PATH` or
  `.nova/kg/lineage.kuzu`; see [Deployment topologies](deployment-topologies.md)).

## Storage backends

`lineage/store.py:AbstractLineageStore` defines the backend interface:
`insert`, `provenance`, `blast_radius` and `replay_chain`.
`lineage/backends/` holds five implementations:

| Backend | Class | Extra | Maturity |
|---|---|---|---|
| SQLite | `SqliteLineageStore` (wraps `LineageStore`) | none | **works today**, the default and the only backend the `nova lineage` queries use (`consume` writes to Kuzu, above) |
| Kuzu (embedded) | `KuzuLineageStore` | `lineage-kuzu` | experimental, library-level |
| Postgres (recursive CTE) | `PostgresLineageStore` | psycopg, through the `server` extra | experimental, library-level |
| Apache AGE (openCypher on Postgres) | `AGELineageStore` | psycopg | experimental, library-level |
| JanusGraph (Gremlin) | `JanusGraphLineageStore` | `janusgraph` | experimental, library-level; runs keyed by `run_id`, assets and artifacts by their canonical ref |

"Library-level" means the backend is implemented and has integration tests, but
no `nova` command selects it yet. `nova lineage-store migrate` imports into the
SQLite store, and `nova lineage-store profile` prints a docker-compose profile for
a Kuzu or JanusGraph deployment. Selecting a non-SQLite backend from the CLI
is not implemented; use the backend classes from Python. Cross-site lineage
federation is **experimental, library-level**: `lineage/federation/` holds a
coordinator app that fans a query out to per-site shard apps with cross-site
tokens (the `federation` extra), and no `nova` command starts it. See the
[lineage migration guide](../lineage/migration-guide.md) for the current
migration path.

## Read next

- [Concepts › Lineage Graph](../concepts.md#lineage-graph)
- [Deployment topologies](deployment-topologies.md)
