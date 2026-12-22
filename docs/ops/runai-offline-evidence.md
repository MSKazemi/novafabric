# Derived evidence from Run:ai exports

**Status: experimental.** Offline only; there is no connector. Tested on synthetic data only,
never against a Run:ai installation, so this is not a statement of Run:ai support.

An operator who is authorized to read the Run:ai control plane saves two JSON files: a workload
list and an audit log. NovaFabric reads them and signs a derived statement about **one**
workload. Nothing calls Run:ai and nothing is sent. No Run Capsule is read or changed.

```bash
nova evidence runai import \
  --workloads workloads.json --audit audit.json --source-version 3.0 \
  --cluster-id "$CLUSTER_ID" --project-id "$PROJECT_ID" --workload-id "$WORKLOAD_ID" \
  --audit-entity-type "$ENTITY_TYPE" --key ed25519.pem -o runai.intoto.json

nova evidence runai verify runai.intoto.json --pubkey signer.pub.pem \
  --workloads workloads.json --audit audit.json
```

## Input

Each file is one JSON object: `{"workloads": [...]}` and `{"audit_logs": [...]}`, using the
field names of the public 3.0 REST API reference. CSV audit downloads are not read. `3.0` is
the only accepted `--source-version`; the files carry no version, so it is your statement.

| Record | Required fields |
|---|---|
| Workload | `id`, `tenantId`, `clusterId`, `projectId`, `phase` |
| Audit | `tenant_id`, `subject`, `action`, `result` |

Limits: 16 MiB and 50,000 records per file.

## Correlation

You state the cluster, project and workload ID from a source other than the exports. An audit
record is linked only when all of these hold: its `entity_type` equals `--audit-entity-type`,
its `entity_id` equals the workload ID, its `tenant_id` equals the workload's `tenantId`, and
its `cluster_id` equals the workload's cluster. Nothing is joined by name, time or order.

The public reference does not say which `entity_type` value or which ID an audit record uses for
a workload. Look at your own export before you rely on a result.

## What is copied

Workload: ID, tenant, cluster and project IDs, name, type, namespace, phase, Kubernetes phase
and source timestamps. Audit: record ID, time, subject and subject type, action, result, entity
type, ID and name, tenant and cluster IDs, HTTP status and request ID. Commands, arguments,
environment variables, images, URLs, source addresses and metadata are not copied. Subject and
workload names can be personal or sensitive; handle the statement accordingly.

## Results

| Status | Exit | When |
|---|---|---|
| `PASS` | 0 | At import: a workload and at least one linked record, no gap. At verify: also a trusted signer, unchanged sources and records that re-derive |
| `UNKNOWN` | 3 | No trusted key, a source not supplied or unreadable, unusable or duplicate records, a partial audit export (`total` above the records present), a record with the right ID but another or no tenant or cluster, a record that matches by name only, or nothing linked |
| `INVALID` | 1 | Bad signature or another signer, a changed source, or two different records with the same ID |

`import` writes the statement for all three results. Input it cannot use (an unsupported
version, malformed or oversize JSON, a bad key) exits 2 and writes nothing.

## Limits of the evidence

The exports are unsigned. The signature is yours, added after collection; it fixes the digests of
the files you supplied and the derived records. It is not a signature by Run:ai. Actors, actions
and phases are what the source claims. Records removed before ingest cannot be detected. Keep the
source files: the statement holds their digests, not their content.
