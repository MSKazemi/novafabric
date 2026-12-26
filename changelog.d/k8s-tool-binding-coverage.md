---
section: Added
---

- **The [tool-call binding report](docs/ops/k8s-tool-call-binding.md) gives audit coverage and source
  digests (experimental, Python API).** Optional fields: `audit_coverage` counts the audit events
  read, matched to a call, unmatched and unusable; `audit_log_sha256` and `otlp_trace_sha256` identify
  the sources used. They are empty when the evidence does not verify. Saved reports without them still load.
