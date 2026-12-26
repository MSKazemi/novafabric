---
section: Fixed
---

- Deleting or purging a capsule no longer reports a complete delete when `NOVA_KUZU_PATH` names a
  lineage file that is not on this host (experimental). The store is named `kuzudb-lineage` under
  `not_erased`, and `nova capsule delete` and `nova retention apply` exit 4, as they already did for
  `NOVA_KUZU_DB_PATH`.
