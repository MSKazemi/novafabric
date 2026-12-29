# RFC-0007 — `nova evidence k8s-audit`: offline evidence from a Kubernetes audit log

**Status:** Accepted (experimental), 2026-12-29
**Authors:** @MSKazemi
**Reviewers:** none beyond the author
**Comment window:** none run
**Related:** [derived audit evidence](../ops/k8s-audit-evidence.md),
[tool-call binding](../ops/k8s-tool-call-binding.md),
[RFC-0005](RFC-0005-runai-offline-evidence-cli.md)

## Summary

Add three experimental commands over a Python API that already exists.
`nova evidence k8s-audit import` signs a derived statement about an exported Kubernetes API audit
log, `verify` checks that statement offline, and `bind` reports what it shows about the MCP tool
calls recorded in a Run Capsule. The commands read local files and never contact a cluster.

## What exists and what does not

| Part | State |
|---|---|
| Deriving and verifying the signed statement (`novafabric.evidence.k8s_audit`) | experimental, Python API |
| Tool-call binding (`novafabric.evidence.k8s_tool_binding`) | experimental, Python API |
| The three `nova evidence k8s-audit` commands | experimental |
| Test on a real cluster | the Python API, on [one kind cluster](../ops/k8s-tool-call-binding.md#try-it-on-a-real-cluster) with an MCP server written for the test; the commands, on synthetic data only |
| Test on OpenShift or with a vendor's MCP server | not done |
| Anything specific to OpenShift | does not exist |
| Collecting the log, a connector, a signed binding report, the statement inside an Evidence Bundle | not part of this proposal |

## Motivation

The API server's audit log says which user asked for what and whether it was allowed, outside any
Run Capsule. Today the derivation and the binding can only be used by writing Python, so an
operator cannot produce or check this evidence in a shell or a CI step. No user request for the
commands is recorded here.

## Detailed design

```text
nova evidence k8s-audit import --audit FILE --namespace NS [--namespace NS ...] --key PEM
    -o STATEMENT [--otlp FILE] [--collected-at TEXT] [--since TIME] [--until TIME]
nova evidence k8s-audit verify STATEMENT [--pubkey PEM] [--audit FILE] [--otlp FILE] [--json]
nova evidence k8s-audit bind CAPSULE --statement STATEMENT [--pubkey PEM] [--audit FILE]
    [--otlp FILE] [--expected-user USER] [-o REPORT]
```

- **Formats.** The statement is the DSSE-signed in-toto statement the Python API already writes,
  predicate `https://novafabric.io/k8s-audit-derivation/v0`. That address is already released, so
  it stays as it is. It is not a new top-level format, and no JSON Schema file is published for it.
  The JSON that `bind` prints is new command output. It is unsigned, and the same files and options
  give the same report.
- **Linking.** A span is linked to an audit event only by the same audit ID. A tool call is linked
  only through its recorded `traceparent` and an audit ID on that span or one below it. Nothing is
  joined by name or time.
- **Scope.** Only events of the namespaces given are copied, and only allow-listed fields. Events
  with no namespace (cluster-scoped requests) are counted, never copied.
- **Time range.** `--since` (inclusive) and `--until` (exclusive) bound the copied events by the
  time the request was received. The statement gets the optional fields `since`, `until` and two
  coverage counts only when a range is given, so a statement without one is as before.
- **Writing.** `import` writes the statement for `PASS`, `UNKNOWN` and `INVALID`. `bind` writes
  only to `-o`, and refuses a path that is an input or a file of the capsule. It never changes the
  capsule.
- **Refusal.** `bind` refuses a capsule whose capture was stopped before its files were redacted.
- **Dependencies.** None are added.

| Exit | `import`, `verify` | `bind` |
|---|---|---|
| 0 | `PASS` | evidence is `PASS`, at least one MCP call is recorded, and every one is `allowed` |
| 1 | `INVALID` | evidence is `INVALID`, or a call is `denied` |
| 2 | unusable input or refused output | the same |
| 3 | `UNKNOWN` | anything else, including no MCP call or an unreadable line |

`verify` answers `UNKNOWN`, not 2, for a source file it cannot read, and `INVALID` for a key file
that is not an Ed25519 public key. Input fields, limits and reasons are in the two guides.

## Drawbacks

- The commands are tested on synthetic data only, and nothing on OpenShift.
- The sources are unsigned. The signature is the ingester's, made after collection, and whole
  lines removed before that cannot be detected.
- `allowed` means that the API server allowed the user it authenticated, often the MCP server's
  service account. It does not name the person or agent behind the call.
- Linking needs a recorder that keeps `params._meta` (`nova mcp-proxy` does, the in-process MCP
  hook does not), a client that sends `traceparent`, and spans that carry the audit ID. Without all
  three a call is `unknown`.
- Exit 1 of `bind` stands for both a denied call and invalid evidence. Only the report tells them
  apart.
- `bind` does not check the capsule's seal, and its report does not say when the capture stopped
  part way after redaction. It judges recorded calls only.
- Three more commands to keep compatible.

## Alternatives considered

- **Python API only** (today): an operator with exported files has to write code.
- **A live connector or an in-cluster collector:** needs credentials and cluster access.
- **A signed binding report:** easier to hand to a third party, but a new stored format. The
  report can be made again from the same files instead.
- **Recording audit events in the capsule:** a sealed capsule is not rewritten, and capture did not
  observe the events.

## Prior art

[RFC-0005](RFC-0005-runai-offline-evidence-cli.md) uses the same pattern for Run:ai: exported
file, allow-listed fields, signed derivation, offline re-derivation and the same exit codes. Its
statement can also name a capsule. This one cannot: the link to a run exists only in the `bind`
report.

## Unresolved questions

Acceptance as experimental, without a comment window, settles whether the commands may land. The
questions below are still open. While the commands are experimental they behave as described above.

1. **Exit 1 of `bind`.** Keep one code for "denied" and "invalid", or separate them?
2. **The report.** Is its JSON a stable interface, or free to change?
3. **Interrupted capture.** May `bind` exit 0 for a capsule whose capture stopped part way? Today
   it can.
4. **Leaving experimental.** Is a test of the commands on a real cluster a condition, and must it
   include OpenShift?
5. **Number.** 0006 is used by a draft that is not in this index yet. If that draft does not land
   first, the numbers have a gap, which the process does not allow.

## Adoption / migration plan

Additive. No existing command, default, capsule or bundle changes. The commands are experimental
and may change.

## Security and threat-model impact

New untrusted input from the shell: an audit log (at most 64 MiB and 50,000 lines of 1 MiB each),
an OTLP/JSON trace (at most 16 MiB), a statement and a capsule. Each file is read only if it is a
regular file within a size limit. Request and response bodies, request URIs, source addresses, user
agents and groups are not copied. User and object names are, in the statement and in the report,
and can be personal or sensitive. A client can forge its own trace context inside its own tenant;
the [guide](../ops/k8s-tool-call-binding.md#more-than-one-tenant) says what is and is not stopped
between tenants.

## Decision log

| Date | Author | Note |
|---|---|---|
| 2026-12-23 | @MSKazemi | First draft, written with the implementation |
| 2026-12-24 | @MSKazemi | Checked against the code: every section filled, existing and proposed parts kept apart, exit codes and limits stated, open decisions listed. `bind` now refuses an unredacted capture and a hard link to a capsule file |
| 2026-12-29 | @MSKazemi | Accepted as experimental, without a comment window |
| 2026-12-29 | @MSKazemi | `--since` and `--until` added to `import` |
| 2026-12-29 | @MSKazemi | `verify --json` added, with the shape that `runai verify --json` prints. |
