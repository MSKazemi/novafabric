---
section: Added
---

- **`GET /api/version` on `nova serve` now reports an optional `identity` block** *(experimental)*: the Run Capsule
  schema version the server writes and, when started with `--topology`, the topology stream's protocols. The response
  is described by `schemas/dashboard-version.schema.json`. The dashboard API contract moves to `1.8`; the change only
  adds a field, so a client that ignores it needs no change.
