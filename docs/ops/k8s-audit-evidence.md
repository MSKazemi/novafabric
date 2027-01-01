# Derived evidence from a Kubernetes audit log

**Status: experimental.** A Python API and `nova evidence k8s-audit`. Tested on synthetic
data and on [one kind cluster](k8s-tool-call-binding.md#try-it-on-a-real-cluster), not on OpenShift.

An operator who is authorized to read the API server's audit log exports it (JSON lines of
`audit.k8s.io/v1` events). NovaFabric reads that file, and optionally an OTLP/JSON trace
export, and signs a derived statement. Nothing runs in the cluster and nothing is sent.

```bash
nova evidence k8s-audit import --audit audit.jsonl --namespace agents \
    --otlp trace.json --key ed25519.pem -o k8s-audit.intoto.json
nova evidence k8s-audit verify k8s-audit.intoto.json --pubkey ed25519.pub.pem \
    --audit audit.jsonl --otlp trace.json
```

Exit codes: 0 `PASS`, 1 `INVALID`, 2 unusable input or refused output, 3 `UNKNOWN`.
`import` writes the statement for 0, 1 and 3, so check the code. For `verify`, a `--pubkey` file
that is not an Ed25519 public key gives `INVALID`, and an audit log or trace it cannot read gives
`UNKNOWN`. `--collected-at` is copied as you wrote it and is not checked.
`verify --json` prints `check` (`consistent`, `invalid` or `unknown`) and `reasons`, with the same
exit codes, and `scope` when the statement's signature holds and the result is not `invalid`. It
prints nothing on stdout when the exit code is 2.

The same from Python:

```python
from pathlib import Path

from novafabric.evidence.k8s_audit import (
    derive_k8s_audit_evidence,
    verify_k8s_audit_evidence,
)
from novafabric.evidence.signing import LocalSigner

signer = LocalSigner(Path("ed25519.pem"))
envelope = derive_k8s_audit_evidence(
    Path("audit.jsonl"),
    namespaces=["agents"],
    otlp_trace=Path("trace.json"),
    signer=signer,
)
result = verify_k8s_audit_evidence(
    envelope,
    trusted_public_key_pem=Path("ed25519.pub.pem").read_bytes(),
    audit_log=Path("audit.jsonl"),
    otlp_trace=Path("trace.json"),
)
print(result.status, result.reasons)
```

## Time range

`--since` and `--until` (experimental) bound which events are copied, by the time the API server
received the request (`requestReceivedTimestamp`, else `stageTimestamp`). `--since` is inside the
range and `--until` is not. Both take an ISO 8601 time, and one without a zone is UTC. The
statement states the range in UTC and counts the events left out (`out_of_range_events`). An event
with no usable time is not copied into a range and makes the result `UNKNOWN`
(`undated_events`). A span whose audit ID is outside the range is an unmatched span, so export the
trace for the same period. The range does not say that the log covers it.

A `PASS` is a `PASS` for what the statement covers, not for the whole log. `verify` prints the
namespaces, the range and the number of events left out (`scope` with `--json`, and in the `bind`
report under `audit_evidence`).

```bash
nova evidence k8s-audit import --audit audit.jsonl --namespace agents \
    --since 2026-01-01T00:00:00Z --until 2026-01-02T00:00:00Z \
    --key ed25519.pem -o k8s-audit.intoto.json
```

A statement made with a range needs this version or a later one to verify. One made without a
range has the same fields as before.

## What is trusted

The audit log and the trace are unsigned. The signature is yours, added after collection: it
fixes the source digests and the derived records. It is not a signature by the cluster and it
does not show that every action was logged. Keep the source files; the statement holds their
digests, not their content.

## Correlation

A span is linked to an audit event only if it carries the same audit ID, in
`http.response.header.audit-id`, `http.request.header.audit-id` or the custom `k8s.audit.id`.
Nothing is joined by time or by name. A span whose audit ID has no record in scope is counted
as a gap.

## What is copied

Audit ID, stages, verb, user and impersonated user names, namespace, resource, object name and
UID, resource version, response code, authorization decision, source timestamps and line
numbers. Request and response bodies, request URIs, source addresses, user agents and groups
are not copied. User and object names can be sensitive; handle the statement accordingly.

## Results

| Status | When |
|---|---|
| `PASS` | Trusted signer, sources unchanged, records re-derive, no gap found |
| `UNKNOWN` | No trusted key, a source not supplied or unreadable, unusable or duplicate lines, a truncated last line, a request with no final stage, an unmatched span, or nothing in scope |
| `INVALID` | Bad signature or another signer, a changed source, events that contradict each other |

`PASS` cannot detect whole lines removed from the log before it was ingested.

## Compared with signing the files yourself

A signature over the exported files already shows that they changed after signing, or that another
key signed them. The statement also does not answer `PASS` for a request with no final stage, a
truncated last line, a trace span whose request is not in the log, or records that contradict each
other. Neither shows a request that was removed before signing and that no span names. Ten made-up
cases, each with both answers, are in
[`test_k8s_audit_review_cases.py`](../../tests/evidence/test_k8s_audit_review_cases.py).

For a workload started through Run:ai, see the
[comparison with the Run:ai records](../integrations/runai.md#compared-with-the-kubernetes-audit-log).
No check compares the two statements.

Limits: audit log 64 MiB and 50,000 lines (1 MiB each), trace 16 MiB, 100,000 spans and 1,000,000 list items. Split larger exports.
