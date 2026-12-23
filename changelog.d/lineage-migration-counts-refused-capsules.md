---
section: Fixed
---

- **A committing `migrate_from_ocs()` call now counts refused capsules toward its totals.** A capsule
  whose lineage was read and then refused added nothing to the byte and value limits of the call, so
  many of them could keep a run going far past those limits. Their unusable lines are now also included
  in `skipped_lines`. A run that used to finish can now raise `MigrationTooLargeError`; pass fewer
  `run_ids` at a time.
