---
section: Fixed
---

- **A capsule whose own manifest does not say which run it has is no longer reported as completely
  erased** (experimental). When the manifest is missing, unreadable, damaged or without a `run_id`,
  a delete or purge removes the rows of the directory name only, and names the local stores that
  still hold rows (`local-lineage`, `local-metadata-store`, `knowledge-graph`) in `not_erased`;
  `nova capsule delete` and `nova retention apply` exit 4. A run id shown in damaged text is not
  used to delete rows, because it could be another run's.
