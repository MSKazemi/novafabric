# Binding MCP tool calls to Kubernetes audit evidence

**Status: experimental.** A Python API only; there is no `nova` command. Tested on synthetic
data only, not on a real cluster (Kubernetes or OpenShift) or a real MCP server.

This reports, for each MCP `tools/call` in a capsule, which API requests it can be linked to,
which API user made them and what the API server decided. It uses the signed envelope from
[derived audit evidence](k8s-audit-evidence.md). It only reads local files.

```python
from pathlib import Path

from novafabric.evidence.k8s_tool_binding import bind_tool_calls_to_k8s_audit

report = bind_tool_calls_to_k8s_audit(
    Path("capsule-dir"),
    envelope,  # from derive_k8s_audit_evidence, with otlp_trace
    trusted_public_key_pem=Path("ed25519.pub.pem").read_bytes(),
    audit_log=Path("audit.jsonl"),
    otlp_trace=Path("trace.json"),
    expected_user="system:serviceaccount:agents:mcp-server",  # optional
)
for call in report.calls:
    print(call.tool_name, call.correlation, call.api_user, call.authorization, call.reasons)
```

## What you need to capture

1. Tool calls recorded by `nova mcp-proxy`, which keeps the request as sent. The in-process
   MCP SDK hook does not record `params._meta`, so its calls stay `unknown`.
2. A client that sends a W3C `traceparent` in `params._meta`, one span per tool call.
3. A trace export in which the span of each API request descends from that span and carries
   the audit ID (see the attributes listed for derived audit evidence).

NovaFabric does not add trace context or spans. Without them every call is `unknown`.

## Results

| `authorization` | Meaning |
|---|---|
| `allowed` | Every linked request is complete and recorded `allow`, one API user is known, and nothing below applies |
| `denied` | A linked request recorded `forbid`, or was answered 401 or 403 |
| `unknown` | Everything else |

A call is not linked (`correlation: unknown`, with a reason) when the envelope does not verify,
the trace context is missing or used by two calls, no span below it has an audit ID, an audit ID
falls under two calls, an audit ID is also carried by a span outside every recorded call, or an
audit ID has no record in the authorized namespaces.

A linked call is not `allowed` when the user is missing or differs between requests, differs
from `expected_user`, a request has no final stage, a request's namespace differs from a
`namespace` argument of the call (as recorded or as sent), the call states no namespace and the
envelope covers more than one, the audit log had unusable lines or a truncated end, a span had
no usable audit ID or two that differ, or `tool-calls.jsonl` has unreadable lines. Tool results are never read
for IDs or approvals.

## What `allowed` does not mean

It says the API server allowed the user it authenticated, often the MCP server's own service
account. It does not identify the person or agent behind the call, the RBAC rule that matched,
or whether a token was delegated. The trace context and spans come from the instrumented
client. The report is not signed and the capsule's seal is not checked; verify the capsule
separately. A request that another component made but that is missing from the trace does not
appear in the report.

The report contains user and object names, which can be sensitive.

## More than one tenant

The binding is meant to fail closed when evidence of two tenants is mixed. Tests swap the
namespace, the API user, the audit ID, the trace, the audit log, the envelope and the signer
between two synthetic tenants, and no swapped call is reported as `allowed`.

| Mixed up | What stops it |
|---|---|
| Another tenant's envelope, audit log or trace export | The signature with the pinned key, and the source digests |
| Another tenant's audit ID in this tenant's trace | The envelope's namespaces, and the namespace the call names |
| One audit ID used by both tenants (a client can choose the ID it sends) | Conflicting events make the envelope `INVALID`; an ID outside the recorded calls links nothing |
| Another tenant's API user in this tenant's namespace | Only `expected_user`; without it the user is reported, not judged |

To keep tenants apart:

- Derive one envelope per tenant, with only that tenant's namespaces, and sign it with a key that
  only that tenant's reports trust. An envelope that covers two tenants puts names of both in one
  report, even for a call that is not `allowed`.
- Set `expected_user`. If one service account serves several tenants, the API user does not tell
  them apart.

Not covered: a client that forges its trace context inside its own tenant, an ingester whose key
is misused, lines removed before the log was exported, approval receipts (they are not read), and
whether the namespaces are isolated in the cluster. The report shows neither where the data was
kept nor that a deployment is sovereign.
