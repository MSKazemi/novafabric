---
section: Fixed
---

- **A capsule delete or retention purge now clears lineage, run-listing, content-search and
  metadata rows by the manifest `run_id`**, not only by the directory name, so a renamed capsule
  leaves none of these behind (experimental). A `run_id` that another capsule in the same store
  has keeps its lineage and metadata rows; a run-listing entry that showed the deleted capsule is
  removed and the next index scan lists the one that stays.
