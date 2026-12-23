---
section: Fixed
---

- **A replay run by `nova serve` or `nova server` no longer evaluates a capsule's tool schemas in the
  server process.** The result says `schema_drift_check: not_checked` when a tool call declares a
  schema, and `exact` mode there reports the capsule as not eligible. `nova replay` checks as before.
