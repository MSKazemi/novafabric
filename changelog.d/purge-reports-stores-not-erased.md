---
section: Changed
---

- `nova retention apply` and `nova capsule delete` (experimental) no longer report a complete delete when
  `NOVAFABRIC_METADATA_BACKEND=postgres` and the run may still be in the PostgreSQL metadata store: they
  warn, record `not_erased` and exit 4. Set `NOVAFABRIC_METADATA_TENANT_ID` to let them delete that
  tenant's rows of the run there. Scripts that treat any non-zero exit as "nothing was deleted" need to
  allow for 4.
