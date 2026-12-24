---
section: Fixed
---

- **A delete or purge no longer keeps another run's rows without saying so** (experimental). When a
  capsule in the store has a manifest that does not say which run it has, the lineage, metadata and
  knowledge-graph rows kept because of it are named in `not_erased` (`local-lineage`,
  `local-metadata-store`, `knowledge-graph`), and `nova capsule delete` and `nova retention apply`
  exit 4. A manifest that is a link to nothing, or a damaged one that still states its own `run_id`,
  no longer keeps the rows of other runs.
- **`nova restore` no longer brings an erased run back in the knowledge graph** (experimental). After
  a retention purge newer than the set, the graph and ingest tracker in the set are not restored; the
  `extract` step says so and how to ingest the restored capsules again.
- **`nova restore` keeps the lineage and metadata rows of a purged `run_id` that another restored
  capsule has** (experimental), as the purge did.
