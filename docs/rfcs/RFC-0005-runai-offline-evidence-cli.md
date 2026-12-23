# RFC-0005 — `nova evidence runai`: offline evidence from Run:ai exports

**Status:** Accepted (experimental), by the coordinator, 2026-12-22
**Authors:** @MSKazemi
**Reviewers:** coordinator
**Comment window:** none run
**Related:** [guide](../ops/runai-offline-evidence.md),
[Kubernetes audit evidence](../ops/k8s-audit-evidence.md)

## Summary

Add two experimental CLI commands. `nova evidence runai import` reads a saved Run:ai workload
list and audit log (JSON) and signs a derived statement about one workload.
`nova evidence runai verify` checks that statement offline. There is no connector.

## Motivation

Run:ai records who did what to a workload in its control plane, outside any Run Capsule. An
operator who may read those records has no way to turn them into a signed, checkable statement
without copying whole API responses, which can hold commands and environment variables.

## Detailed design

```text
nova evidence runai import --workloads F --audit F --source-version 3.0
    --cluster-id ID --project-id ID --workload-id ID --audit-entity-type T
    --key PEM -o F [--collected-at TEXT] [--capsule DIR]
nova evidence runai verify STATEMENT [--pubkey PEM] [--workloads F] [--audit F]
    [--capsule DIR] [--bundle ZIP]
```

- The output is a DSSE-signed in-toto statement, predicate
  `https://novafabric.ai/runai-offline-derivation/v0`. It is not a new top-level format.
- An audit record is linked only on entity type, workload ID, tenant and cluster together.
  Nothing is joined by name, time or order.
- Only allow-listed fields are copied.
- Exit codes: 0 `PASS`, 1 `INVALID`, 2 unusable input, 3 `UNKNOWN`.
- No new dependency, no network call, no capsule changed. A capsule is read only when named.
- Optional binding: `--capsule` adds `capsule: {run_id, capsule_hash}` to the predicate, the root
  an Evidence Bundle of that capsule signs. The field is absent otherwise. The link is the
  operator's statement. `verify` checks it against the capsule or a bundle of it; the bundle
  format does not change.

Input fields, limits and results are in the [guide](../ops/runai-offline-evidence.md).

## Drawbacks

- Tested on synthetic data only, never against a Run:ai installation.
- The public reference does not say which audit entity type or ID stands for a workload, so the
  operator states the type.
- The exports are unsigned: the signature is the ingester's.

## Alternatives considered

- **A live API connector:** needs credentials and network access; left for a later proposal.
- **Python API only,** like the Kubernetes audit importer: an operator with exported files would
  have to write code.
- **Recording the data as model or tool events:** scheduling records are neither.

## Prior art

The Kubernetes audit importer in `novafabric.evidence` uses the same pattern: exported file,
allow-listed fields, signed derivation, offline re-derivation.

## Unresolved questions

Carrying the statement inside the Evidence Bundle, CSV audit downloads, other source versions,
and a connector.

## Adoption / migration plan

Additive. Nothing existing changes. The commands are experimental and may change.

## Security and threat-model impact

New untrusted input: two local JSON files, limited to 16 MiB, 50,000 records and bounded
nesting. Output is refused inside a sealed capsule. Subject and workload names are copied and can
be personal or sensitive.

## Decision log

| Date | Author | Note |
|---|---|---|
| 2026-12-22 | @MSKazemi | Written after the first implementation; accepted as experimental |
| 2026-12-23 | @MSKazemi | Added the optional capsule binding and its check against a bundle |
