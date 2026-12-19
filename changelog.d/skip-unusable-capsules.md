---
section: Fixed
---

- **One damaged capsule no longer fails queries over the whole store.** A capsule with no
  `created_at`, or an unreadable manifest or record, is left out and named: `nova query`,
  `nova view run` and `nova export-blob` warn on stderr, and query, filter and widget results
  carry `unusable_capsules` (`total`, `capsule_ids`), which the dashboard shows. A `root` or
  `tree` result is then reported as incomplete. `nova drift collect` still refuses such a store
  for its window-based outputs.
