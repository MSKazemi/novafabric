---
section: Fixed
---

- **A delete keeps rows another capsule may still need** (experimental): tenant metadata rows stay
  while another capsule in the store has the `run_id`. A capsule whose manifest is damaged keeps
  the rows of its directory name and of any `run_id` it still shows; one whose manifest cannot be
  read keeps the rows of every `run_id` being deleted, so repair or remove it before deleting for
  erasure.
- **A capsule whose `run_id` is written as a number now has its lineage and run-listing rows
  removed** on delete.
