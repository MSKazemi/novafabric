---
section: Added
---

- **`nova evidence k8s-audit` (experimental).** `import` signs a derived statement about an
  exported Kubernetes API audit log, `verify` checks it offline (`--json` for scripts), and
  `bind` reports what it shows about the MCP tool calls in a Run Capsule. Calls that cannot be
  linked through trace and audit IDs are `unknown`. `import --since` and `--until` bound which
  events are copied; a statement made with a range needs this version or later to verify.
  `verify` and `bind` state the namespaces and time range a statement covers and how many
  events it left out.
  Offline files only; the commands are tested on synthetic data only. See
  [RFC-0007](docs/rfcs/RFC-0007-k8s-audit-offline-evidence-cli.md).
