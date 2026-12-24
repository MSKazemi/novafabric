---
section: Fixed
---

- After the knowledge-graph store was deleted while `ingest_tracker.db` stayed,
  `ingest-all` skipped every capsule and reported success over an empty graph.
  Creating a new store now empties the tracker beside it (works today).
