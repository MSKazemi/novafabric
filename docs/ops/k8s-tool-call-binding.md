# Binding MCP tool calls to Kubernetes audit evidence

**Status: experimental.** A Python API and `nova evidence k8s-audit bind`. Tested on synthetic
data and on [one kind cluster](#try-it-on-a-real-cluster) with an MCP server written for the test,
not on OpenShift or with a vendor's MCP server.

This reports, for each MCP `tools/call` in a capsule, which API requests it can be linked to,
which API user made them and what the API server decided. It uses the signed envelope from
[derived audit evidence](k8s-audit-evidence.md). It only reads local files.

```bash
nova evidence k8s-audit bind capsule-dir --statement k8s-audit.intoto.json \
    --pubkey ed25519.pub.pem --audit audit.jsonl --otlp trace.json \
    --expected-user system:serviceaccount:agents:mcp-server -o binding.json
```

The command exits 0 only when the evidence is `PASS` and every call is `allowed`, 1 when the
evidence is `INVALID` or a call is `denied`, 2 when an input is unreadable or the output is
refused, and 3 otherwise, including a capsule with no MCP tool calls. It takes a capsule
directory, not a run ID, and refuses one whose capture was stopped before its files were redacted
(run `nova doctor --recover` first). It says nothing about tool calls that were never recorded.

The same from Python:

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

`report.maturity` is `experimental`: the maturity of the binding itself, not a grade of the
evidence. The field is optional and can hold `works today`, `experimental` or `planned`. A saved
report without it still loads, with `None`.

The report also names its sources and counts the audit events. `audit_log_sha256` and
`otlp_trace_sha256` are the SHA-256 of the audit log and trace export used, next to
`tool_calls_sha256`. `audit_coverage` counts the non-blank lines of the audit log:

| Count | Meaning |
|---|---|
| `read` | All of them: the sum of the three below |
| `matched` | Events whose audit ID is among the `requests` of a call |
| `unmatched` | Other usable events, for example of another namespace, or of a call that could not be linked. It does not show that no tool call caused them |
| `unusable` | Lines that could not be used as an audit event |

A request has one event per stage, so these count events, not requests. A `matched` event need not
be `allowed`. Lines removed before the export are not counted. All three fields are `None` when the
evidence did not verify; `otlp_trace_sha256` is also `None` when the envelope has no trace source. A
report saved without them still loads.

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

A linked call is not `allowed` when the user is missing or differs between requests, differs from
`expected_user`, a request has no final stage, a request's namespace differs from a `namespace`
argument of the call (as recorded or as sent), the call states no namespace and the envelope covers
more than one, a span below the call has an `http.` attribute but no audit ID, the call's trace has a
request that cannot be placed, the audit log had
unusable lines or a truncated end, a span had no usable audit ID or two that differ, or
`tool-calls.jsonl` has unreadable lines. Tool results are never read for IDs or approvals.

`tool_status` is what the MCP server answered and `authorization` what the API server decided, so
they can differ: a refused read that the tool reports as a success is `denied`, and an allowed read
after which the tool failed is `allowed` with `tool_status: error`. A tool that asks another backend,
such as a tracing store, makes no API request and is `unknown`.

**An HTTP request without an audit ID makes the call `unknown`** (reason
`request_without_audit_id`), because it may be an API request that the report cannot show. This is
on purpose also so when the call asks a backend that is not Kubernetes besides the API server, and
when the HTTP request between the MCP client and server has a span of its own. A refused call stays
`denied`. To get `allowed`, use an MCP server that asks only the API server and records the
`Audit-ID` answer header on every request span, and do not trace the HTTP transport of MCP itself.

**A request that cannot be placed makes the calls of its trace `unknown`** (reason `request_not_placed`).
A request here is a span with an audit ID or an `http.` attribute. It is known to be outside a call only
when it and the call lead up to the same span, such as the agent's run. That fails when a span between them
is not in the export, has no parent, has two parents, or is more than 128 levels deep. The request may then
be one of the call, even one that was refused, so `reasons` names it but `requests` does not. To get
`allowed`, export every span of the trace, from the agent's first span down.

[`cases.json`](../../tests/fixtures/mcp_k8s_correlation/cases.json) holds 22 made-up cases with the
calls, audit events, spans and expected result of each.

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

## Threats

| Threat | Result | Checked by a test |
|---|---|---|
| A tenant's agent names another namespace, and RBAC refuses it | `denied`, or `unknown` in a statement without that namespace | yes |
| RBAC lets an identity of another tenant in | `allowed`, unless `expected_user` is set | yes |
| Two OIDC issuers have a user with the same name | Told apart only by the prefix the API server adds (`--oidc-username-prefix`); without one they are one user | with a prefix |
| One service account serves several tenants (a delegated or "confused" MCP server) | Not told apart: the audit log holds no delegation | no |
| A tenant sends another tenant's audit ID | The statement over that log is `INVALID`, so nothing is `allowed`. A tenant that learns an audit ID can spoil the other's evidence this way, not forge it | yes |
| A tool result or an approval receipt claims an approval | Ignored: receipts are not read | yes |
| A token, request body or address in the sources | Not copied to the report or the statement. The capsule keeps the tool call's own arguments and results | yes |
| A client forges its trace context inside its own tenant | Not detected | no |
| The ingester's signing key is misused, or one key signs for both tenants | Not detected: use one key per tenant | no |
| Audit lines removed before the export | Not detected | no |
| The server makes a request whose HTTP span has no audit ID | `unknown` | yes |
| A request whose span cannot be placed below or outside the call, because a span of the trace was lost | `unknown`; a refused request is not reported as `denied` | yes |
| The same, but the request is in another trace than the call | Not detected: the call can be `allowed` on its other requests | no |
| The server makes a request without a span, or with one that has no audit ID and no `http.` attribute | Not detected: the call can be `allowed` on its other requests | no |
| A gateway between client and server changes the request | Not detected: only the request the proxy saw is recorded | no |

Outside this check: whether the namespaces, their network and their egress are isolated in the cluster,
OpenShift's Security Context Constraints and user-defined networks, and how long each tenant's
evidence is kept or when it is destroyed. The report shows neither where data was kept nor that a
deployment is sovereign.

Deriving, binding and verifying read local files and open no network connection (tested). The
statement is a DSSE envelope with an in-toto payload and an Ed25519 signature, so another program can
check it: [`check_statement.py`](../../examples/k8s-two-tenant-binding/check_statement.py) does, without NovaFabric.

## Try it on a real cluster

[`examples/k8s-two-tenant-binding/`](../../examples/k8s-two-tenant-binding/README.md) (experimental)
starts a throwaway kind cluster, makes real calls with two tenants' service accounts and runs these
swaps on the real audit log:

```bash
scripts/k8s_binding_kind_smoke.sh
```

It passed on 2026-12-24 on one kind cluster with Kubernetes 1.37.0. No other cluster was tried.
