---
section: Changed
---

- `nova retention apply` and `nova capsule delete` (experimental) now also report a configured
  PostgreSQL registry or lineage store and configured KuzuDB, JanusGraph or other non-SQLite
  lineage backends as not erased: they warn, record `not_erased` and exit 4. None of these is
  cleared; remove the run's rows there yourself. A host with `NOVAFABRIC_POSTGRES_DSN` set or a
  `.nova/kg/lineage.kuzu` file now exits 4 where it exited 0. Exit 0 does not prove that another
  host or your own code kept nothing.
