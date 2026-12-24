---
section: Changed
---

- `nova retention apply` and `nova capsule delete` (experimental) now also report a configured
  PostgreSQL registry or lineage store, JanusGraph and other non-SQLite lineage backends as not erased:
  they warn, record `not_erased` and exit 4. None of these is cleared; remove the run's rows there
  yourself. A KuzuDB lineage file (`.nova/kg/lineage.kuzu`) is cleared, and named only when that did not
  work. A host with `NOVAFABRIC_POSTGRES_DSN` set now exits 4 where it exited 0. Exit 0 does not prove
  that another host or your own code kept nothing.
