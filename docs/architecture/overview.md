# System overview and the five primitives

[Architecture, as built](README.md) › Overview

> Verified against code on 2026-11-27; the code map and the processes that read capsules were updated on 2026-12-24.

NovaFabric is built from **five primitives**: Asset Registry, Run Capsule,
Replay, Lineage and Evidence Bundle. **Capture → Seal → Replay → Diff → Audit**
is the sequence that connects them. Cryptographic sealing (NovaSeal) is a trust
layer over capsules and bundles, not a sixth primitive.

![The five primitives around the Run Capsule](../assets/architecture/primitives.svg)

## The invariant everything follows

> **The Run Capsule on disk is the source of truth.** The lineage graph and the runs
> index are derived from capsules, and can be rebuilt from them.

The asset registry (assets, eval results, promotions, approvals) is **not**
derived from capsules and cannot be rebuilt: back it up with `nova backup create`, or
[stop the server before you copy `registry.db`](../ops/backup-restore.md#copy-or-replace-the-registry-file). The server
metadata database is only partly rebuildable (`nova rebuild-metadata-db` restores
capsule records from the object store), so back it up too.

Three consequences of this invariant are visible in the code:

- The **lineage index** is rebuilt from each capsule's `lineage.jsonl`.
  `lineage/_importer.py:index_capsule_lineage` replaces a capsule's rows rather
  than accumulating them.
- **Sealing reads only the capsule.** The signed payload is the capsule's own
  manifest, `capsule.yaml`, which carries a SHA-256 digest of every other
  evidence file in the capsule
  (`capture/orchestrator.py`, `trust/novaseal/__init__.py:NovaSeal.seal`).
- **There are only two top-level formats.** The Run Capsule is a directory and
  the Evidence Bundle is a ZIP. Everything else, such as `replay_result.yaml` or
  a diff report, is a report about a capsule, not a new container format.

## The five primitives

| # | Primitive | As built | Lives in | Maturity |
|---|---|---|---|---|
| 1 | **Asset Registry** | A SQLite registry of versioned assets (`name@version`) with a six-state lifecycle: `development`, `validated`, `pending_approval`, `staging`, `production`, `archived` | `registry/service.py`, `registry/store.py`, `spec/models.py:AssetStatus` | works today |
| 2 | **Run Capsule** | A directory named by a 26-character ULID, holding the manifest, call streams, environment, outputs and the redaction proof of one execution. Written by `nova capture`, or from inside the process by a framework adapter or the `@agent` decorator (`novafabric.sdk.agent`; [same finalization, no maskers](run-capsule.md#capsules-written-inside-a-framework-call)) | `capture/orchestrator.py:CaptureOrchestrator`, `capture/capsule.py:CapsuleWriter`, `src/novafabric/schemas/run-capsule.schema.json` (in force; the repo-root `schemas/run-capsule.schema.json` is the v1.0 target) | works today (on-disk format not frozen before v1.0) |
| 3 | **Replay** | Re-runs a capsule's command with recorded model responses (and recorded SDK errors; Anthropic: experimental, tested mostly against a stand-in SDK) and recorded MCP tool results, while other tools run live; or analyses the capsule without executing anything. Replay modes `mocked` and `intervention`; capsule checks `forensic`, `exact` and `semantic`. `mocked` refuses a capsule that records no command to re-run. | `replay/_engine.py:ReplayEngine`, `cli/replay.py` | works today; `intervention` mode is experimental |
| 4 | **Lineage** | A directed graph of runs, assets and artifacts, written per capsule and indexed into SQLite | `lineage/_writer.py`, `lineage/_store.py`, `lineage/backends/` | works today (SQLite); other backends experimental |
| 5 | **Evidence Bundle** | A ZIP holding the capsule, a lineage subgraph, Ed25519-signed in-toto DSSE attestations and vendored schemas | `evidence/bundle.py:EvidenceBundleBuilder`, `cli/export_evidence.py` | works today |

```mermaid
flowchart LR
    W[Workload] -->|nova capture| RC[(Run Capsule<br/>source of truth)]
    AR[Asset Registry<br/>registry.db] -. "assets.jsonl<br/>consumed" .- RC
    RC -->|lineage.jsonl| LG[Lineage index<br/>lineage_nodes / lineage_edges]
    RC -->|nova replay| RP[replay_result.yaml]
    RC -->|nova diff A B| DF[Diff report]
    RC -->|nova export-evidence| EB[[Evidence Bundle ZIP]]
    NS{{NovaSeal<br/>trust layer}} -. seals .-> RC
```

## How the code is organised

Everything is in `src/novafabric/`. The [subsystem map](../architecture.md#subsystem-map)
lists every package. The ones that implement the five primitives, and the
processes that read them:

```mermaid
flowchart TB
    subgraph core["Core path"]
        cli["cli/  (nova …)"] --> cap["capture/  orchestrator, hooks, secrets"]
        cap --> run["runners/  local · docker · slurm · kubernetes · lsf · pbs"]
        cap --> mask["masking/  pluggable maskers"]
    end
    subgraph trust["Trust layer"]
        seal["trust/novaseal/  DSSE · RFC 3161 · Merkle log"]
        ev["evidence/  bundle · in-toto · merkle root"]
    end
    subgraph reason["Reasoning over runs"]
        rep["replay/"]
        diff["diff/"]
        lin["lineage/"]
        aud["compliance/audit/  (nova audit)"]
    end
    subgraph readers["Read surfaces and servers"]
        ui["serve/  local dashboard"]
        srv["server/  team API"]
        mcp["mcp/  read-only evidence server (stdio)"]
        kg["kg/  knowledge graph worker (Kuzu)"]
        jobs[("jobs/  jobs.db<br/>server replay jobs")]
    end
    ui --> capsule
    srv --> capsule
    mcp --> capsule
    ui --> kg
    srv --> jobs
    cap --> seal
    cap --> lin
    rep & diff & aud & ev --> capsule[("capsule directory")]
```

## What runs where

- **Capture runs inside the workload's own process.** The runner puts a
  `sitecustomize.py` hook loader on the child's `PYTHONPATH`
  (`runners/_sitecustomize.py`). The hooks record calls in-process. No daemon or
  server is involved.
- **Everything after capture is a CLI command over a capsule directory.**
  `nova replay` and `nova diff` take a capsule path or a run ID; `nova verify` and
  `nova export-evidence` take a capsule directory path; `nova audit` works over a
  data directory
  (`--data-dir`, with `nova audit map --capsule <id>` for a single capsule).
- **Servers are optional.** See [Deployment topologies](deployment-topologies.md)
  for `nova serve` (local dashboard, experimental) and `nova server` (team server,
  experimental).
- **The MCP evidence server is a separate boundary.** `nova mcp serve --scope DIR`
  (experimental) answers an MCP client over stdio about the capsules and bundles
  under the scope directories. It opens no network listener, writes nothing and
  returns no prompt or response content
  ([MCP evidence server](../integrations/mcp-evidence-server.md)).
- **The knowledge graph runs out of process.** `nova serve` never opens the Kuzu
  store itself: each operation runs in a `kg.worker` process, one at a time, so a
  damaged store cannot take the server down (experimental; `kg/isolated.py`).

## Read next

- [The pipeline](pipeline.md): each verb, step by step.
- [Run Capsule anatomy](run-capsule.md): what is inside the directory.
- [Concepts](../concepts.md): the conceptual reference for every noun used here.
