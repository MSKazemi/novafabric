---
section: Fixed
---

- **A second approval of a proposal keeps the first one (experimental).** `nova seal approve` used to
  overwrite the stored approval. The replaced file now stays under
  `promote/<capsule id>/approval-replaced/`, `nova seal verify` prints a `replaced approval` line for
  each, and `nova seal migrate-bundles` copies them. Only the latest approval counts, as before, and
  earlier releases read the store as they did. When the earlier approval cannot be kept, nothing is
  approved and the command exits 1.
