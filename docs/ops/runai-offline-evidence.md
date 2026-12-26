# Derived evidence from Run:ai exports

**Status: experimental.** Offline only; there is no connector. Tested on synthetic data only,
never against a Run:ai installation, so this is not a statement of Run:ai support.

An operator who is authorized to read the Run:ai control plane saves two JSON files: a workload
list and an audit log. NovaFabric reads them and signs a derived statement about **one**
workload. Nothing calls Run:ai and nothing is sent. A Run Capsule is read only when you name one
with `--capsule`, and it is never changed.

```bash
nova evidence runai import \
  --workloads workloads.json --audit audit.json --source-version 3.0 \
  --cluster-id "$CLUSTER_ID" --project-id "$PROJECT_ID" --workload-id "$WORKLOAD_ID" \
  --audit-entity-type "$ENTITY_TYPE" --key ed25519.pem -o runai.intoto.json

nova evidence runai verify runai.intoto.json --pubkey signer.pub.pem \
  --workloads workloads.json --audit audit.json
```

## Bind a Run Capsule

`import --capsule DIR` adds that capsule's `run_id` and root to the signed statement. **You state
the link.** Nothing in the exports or the capsule shows that the workload produced the run.

```bash
nova evidence runai import ... --capsule path/to/capsule -o runai.intoto.json
nova export-evidence path/to/capsule --key ed25519.pem --output bundle.zip
nova evidence runai verify runai.intoto.json --pubkey signer.pub.pem \
  --workloads workloads.json --audit audit.json --bundle bundle.zip
```

The root is the one `nova export-evidence` signs, so `verify` accepts the capsule directory
(`--capsule`), an Evidence Bundle made from it (`--bundle`), or both; each one supplied must
match. A bundle is verified whole, but its signer is not pinned here: use
`nova verify bundle.zip --public-key` for that. The statement is a separate file next to the
bundle, not a member of it.

Seal the capsule before you bind it: sealing afterwards changes the root. Files added after
sealing are left out of the root, as they are left out of the bundle. A capsule with a broken
seal or a symbolic link is refused, and the output may not be inside the capsule.

A version without this option reports a bound statement as `INVALID`. A statement made without
`--capsule` is unchanged.

To try the chain with a local synthetic agent, see the [Run:ai integration guide](../integrations/runai.md).

## Input

Each file is one JSON object: `{"workloads": [...]}` and `{"audit_logs": [...]}`, using the
field names of the public 3.0 REST API reference. CSV audit downloads are not read. `3.0` is
the only accepted `--source-version`; the files carry no version, so it is your statement.

| Record | Required fields |
|---|---|
| Workload | `id`, `tenantId`, `clusterId`, `projectId`, `phase` |
| Audit | `tenant_id`, `subject`, `action`, `result` |

Limits: 16 MiB and 50,000 records per file.

The API returns both lists in pages (`next`). Put every page into one array yourself; `next` is
not followed. A workload file that still has a non-null `next` is reported as partial
(`workload_partial_export`, `UNKNOWN`), so remove it once you have every page. An audit export with
fewer records than its `total` is reported as partial.

The field names were compared with the upstream OpenAPI files at tag 3.0.33 of
[dsx-ai-factory/run-ai](https://github.com/dsx-ai-factory/run-ai) (Apache-2.0). The revision and
the synthetic fixtures' digests are in
[`tests/fixtures/runai/MANIFEST.json`](../../tests/fixtures/runai/MANIFEST.json).

## Correlation

You state the cluster, project and workload ID from a source other than the exports. An audit
record is linked only when all of these hold: its `entity_type` equals `--audit-entity-type`,
its `entity_id` equals the workload ID, its `tenant_id` equals the workload's `tenantId`, and
its `cluster_id` equals the workload's cluster. Nothing is joined by name, time or order.

The public reference does not say which `entity_type` value or which ID an audit record uses for
a workload. Look at your own export before you rely on a result.

Run:ai's [Event history](https://docs.nvidia.com/run-ai/self-hosted/documentation/installation-and-configuration/operate/observability/event-history)
page says that workload submissions are not audited (read on 2026-12-24). If your export holds no
other record of the workload, the result is `UNKNOWN` (`no_audit_records_linked`). The
[comparison with the Kubernetes audit log](../integrations/runai.md#compared-with-the-kubernetes-audit-log)
shows what each source adds.

## What is copied

Workload: ID, tenant, cluster and project IDs, name, type, namespace, phase, Kubernetes phase
and source timestamps. Audit: record ID, time, subject and subject type, action, result, entity
type, ID and name, tenant and cluster IDs, HTTP status and request ID. Commands, arguments,
environment variables, images, URLs, source addresses and metadata are not copied. Subject and
workload names can be personal or sensitive; handle the statement accordingly.

## Results

| Status | Exit | When |
|---|---|---|
| `PASS` | 0 | At import: a workload and at least one linked record, no gap. At verify: also a trusted signer, unchanged sources, records that re-derive and, for a bound statement, a matching capsule or bundle |
| `UNKNOWN` | 3 | No trusted key, a source not supplied or unreadable, a bound statement with neither `--capsule` nor `--bundle`, an unbound statement with either, a capsule or bundle that cannot be read, unusable or duplicate records, a partial audit export (`total` above the records present), a partial workload list (`next` present), a record with the right ID but another or no tenant or cluster, a record that matches by name only, or nothing linked |
| `INVALID` | 1 | Bad signature or another signer, a changed source, two different records with the same ID, a capsule that differs or whose seal fails, or a bundle that fails verification or does not hold the bound capsule |

`nova evidence runai verify --json` *(experimental)* prints `{"check": "consistent"|"invalid"|"unknown",
"reasons": [...]}` for `PASS`, `INVALID` and `UNKNOWN`, with the same exit codes. `nova serve` can make the same
check of uploaded files ([console route](../api-reference.md#checks-on-uploaded-files-experimental), experimental).

`import` writes the statement for all three results. Input it cannot use (an unsupported
version, malformed or oversize JSON, a bad key, a refused capsule) exits 2 and writes nothing.

## Limits of the evidence

The exports are unsigned. The signature is yours, added after collection; it fixes the digests of
the files you supplied and the derived records. It is not a signature by Run:ai. Actors, actions
and phases are what the source claims. Records removed before ingest cannot be detected. Keep the
source files: the statement holds their digests, not their content.
