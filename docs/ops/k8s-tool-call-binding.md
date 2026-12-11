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
falls under two calls, or an audit ID has no record in the authorized namespaces.

A linked call is not `allowed` when the user is missing or differs between requests, differs
from `expected_user`, a request has no final stage, a request's namespace differs from the
call's `namespace` argument, the audit log had unusable lines or a truncated end, an audit-ID
span was ambiguous, or `tool-calls.jsonl` has unreadable lines. Tool results are never read
for IDs or approvals.

## What `allowed` does not mean

It says the API server allowed the user it authenticated, often the MCP server's own service
account. It does not identify the person or agent behind the call, the RBAC rule that matched,
or whether a token was delegated. The trace context and spans come from the instrumented
client. The report is not signed and the capsule's seal is not checked; verify the capsule
separately. A request that another component made but that is missing from the trace does not
appear in the report.

The report contains user and object names, which can be sensitive.
