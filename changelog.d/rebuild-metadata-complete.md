---
section: Fixed
---

- **Fixed:** `nova rebuild-metadata-db` no longer drops a run whose capsule bytes are identical to
  another run's: the `capsules` table now holds one row for each commit (unique on tenant, run and
  version, not on `capsule_uri`). A commit that a checkpoint lists and the store no longer holds
  now makes the rebuild `Incomplete` (exit 1, `ok: false` from the API) instead of a warning. A
  database made by an earlier version cannot hold the new rows: rebuild into a new file.
