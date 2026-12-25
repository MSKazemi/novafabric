---
section: Added
---

- Deleting or purging a capsule can now also remove its run from the lineage tables of the PostgreSQL
  databases that `NOVAFABRIC_POSTGRES_DSN` and `NOVA_DSN` name, and from the JanusGraph lineage graph at
  `NOVA_JANUSGRAPH_URL` (experimental). It does so only with the new
  `NOVAFABRIC_PURGE_SHARED_LINEAGE=1`, because other capsule stores can share these databases. Without
  the setting nothing changes: they are named under `not_erased` and the command exits 4. A store that
  is unreachable, refuses, or may still hold the run stays named. Apache AGE is not cleared. Each
  run that a purge asks one of these stores to remove gets a `run.index_delete` audit entry with the
  stores under `cleared` and `may_remain`.
