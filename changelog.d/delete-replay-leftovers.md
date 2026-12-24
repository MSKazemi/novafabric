---
section: Fixed
---

- Deleting or purging a capsule now removes the server's replay jobs of that capsule, with their
  stored reports (experimental). Replay output that is kept, Evidence Bundles and seal proposals of
  the run are now named under `not_erased` (`replay-outputs`, `evidence-bundles`,
  `seal-proposals`). `nova capsule delete` and `nova retention apply` therefore exit 4 for a run
  that has one of them, where they exited 0 before.
