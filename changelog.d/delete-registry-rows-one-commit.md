---
section: Fixed
---

- **A failed capsule delete keeps the run's registry rows (works today).** Removing the
  content-search rows committed the registry database early, so a delete that failed later kept the
  capsule but could lose its runs-cache and search rows, and part of its lineage. With content
  indexing off, the search rows stayed lost. The registry rows now go in one commit, for
  `nova capsule delete`, the server delete routes, retention sweeps and the erasure step of a
  restore.
