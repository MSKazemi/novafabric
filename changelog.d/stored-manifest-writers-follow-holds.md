---
section: Security
---

- **The last two writers of a stored `capsule.yaml` follow legal holds and WORM locks and leave an audit
  entry** (experimental). `record_registered_model` (MLflow, Python API) raises `MlflowLinkError` for a
  held capsule, or when the audit log cannot take the entry. `nova serve` no longer counts a repeated
  OTLP request in such a capsule; the sender gets the same answer, and the server log says why. Each
  change is one `capsule.rewrite` entry.
