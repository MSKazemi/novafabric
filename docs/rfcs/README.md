# RFCs

This directory holds NovaFabric's public **requests for comment** — the
deliberative record for non-trivial changes.

- **How the process works:** [RFC process](../governance/rfc-process.md)
- **Template:** [`_template.md`](_template.md)
- **Accepted architectural decisions:** [decisions index](../decisions.md)

## Do I need an RFC?

| Your change | Channel |
|---|---|
| Bug fix, test, docs, refactor that preserves behavior | Pull request |
| New optional adapter, no core changes | Pull request |
| New CLI command or a changed default flag | **RFC** |
| Schema change (Run Capsule, Evidence Bundle, Asset Spec) | **RFC** |
| New runtime dependency | **RFC** |
| Storage format or backend change | **RFC** |
| Anything touching the security posture | **RFC** |
| Not sure | [Ask in Discussions](https://github.com/MSKazemi/novafabric/discussions) |

Asking is always cheaper than writing the wrong document. A maintainer will
answer within a week.

## Index

| RFC | Title | Status | Window |
|---|---|---|---|
| [0001](RFC-0001-runs-partition-key-vs-tenant-idempotency.md) | `runs` partition key vs. tenant idempotency | **Accepted** (option C) | closed 2026-08-06 |
| [0002](RFC-0002-required-checks-and-review.md) | Required checks, review rules and emergency override on `main` | **Accepted** (D1, D2, D4, D6) | none run |
| [0003](RFC-0003-server-storage-236.md) | Optional durable object storage for the server's finalized capsules | **Draft** (an experimental, opt-in store exists) | not started |
| [0004](RFC-0004-mcp-remote-http-246.md) | Opt-in remote Streamable HTTP transport for the MCP evidence server | **Draft** (blocked on tenant-partitioned capsule storage) | not started |
| [0005](RFC-0005-runai-offline-evidence-cli.md) | `nova evidence runai`: offline evidence from Run:ai exports | **Accepted** (experimental) | none run |
| [0007](RFC-0007-k8s-audit-offline-evidence-cli.md) | `nova evidence k8s-audit`: offline evidence from a Kubernetes audit log | **Accepted** (experimental) | none run |
| [0008](RFC-0008-gateway-receipt-stream.md) | The AI gateway receipt record stream | **Proposed** (experimental stream exists) | not started |

RFC-0001 is the worked example: a real defect, four options with no free one,
accepted as option C and implemented the same day. Read it before writing your
first RFC — it shows the level of "what does this cost?" the process expects.
