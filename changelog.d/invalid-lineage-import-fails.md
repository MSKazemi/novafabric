---
section: Fixed
---

- **A lineage import of invalid input no longer reports success.** `nova lineage import` exits 1
  and `POST /api/lineage/import` answers `"ok": false` with `invalid_runs` when a capsule's
  `lineage.jsonl` cannot be imported. A capsule with no `lineage.jsonl` is not a failure. Capture
  now logs how many torn source lines it left out of a capsule's lineage.
