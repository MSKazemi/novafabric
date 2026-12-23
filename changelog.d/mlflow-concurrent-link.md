---
section: Fixed
---

- **Two MLflow links racing on one run no longer overwrite each other's tags.** With
  `dry_run=False`, `link_run` (experimental) now holds a lock beside the capsule directory while it
  reads and writes the run. A second link gets `link_in_progress`; link again later. Where no lock
  can be taken, including on Windows and in a read-only capsule store, `link_run` now returns
  `lock_unavailable` and writes no tag.
