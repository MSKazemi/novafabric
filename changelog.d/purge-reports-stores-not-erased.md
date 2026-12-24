---
section: Changed
---

- `nova retention apply` and `nova capsule delete` (experimental) no longer report a complete delete when
  `NOVAFABRIC_METADATA_BACKEND=postgres`: the PostgreSQL metadata store is not cleared, so they warn,
  record `not_erased` and exit 4. Scripts that treat any non-zero exit as "nothing was deleted" need
  to allow for 4. Delete the run's rows there yourself. Non-SQLite lineage backends are not cleared
  either and are not detected.
