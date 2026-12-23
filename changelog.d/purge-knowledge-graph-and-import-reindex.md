---
section: Fixed
---

- **A purge or delete now removes the run from the local knowledge graph** (experimental): its
  edge contributions, its ID on the edges and its ingest-tracker row. If the graph is locked or
  cannot be opened, the capsule is kept and the delete fails.
- **`nova capsule import` no longer writes back the index or lineage rows of a run deleted while
  it was being indexed.**
