---
section: Fixed
---

- **A bulk delete no longer leaves deleted runs in the knowledge graph** when an ingest runs while
  it works (experimental). The graph is purged again after the deletes; if that fails, the items
  report `error` with code `graph_purge_failed` and `not_erased` names `knowledge-graph`.
- **Capsule deletes and retention purges wait for the knowledge graph without holding the SQLite
  write lock**, and read the store's manifests once per batch instead of once per capsule.
