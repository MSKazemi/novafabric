---
section: Fixed
---

- **The run tree and lineage answers now say when a capsule's seal does not verify.** The run
  tree, child runs and run lineage edges flag each such run with `seal_invalid`, the last two
  and the OpenLineage events add `seal_status` and `seal_reason` for the run asked about, and a
  lineage import, which still imports, lists such capsules in `seal_invalid_runs`. The dashboard
  shows it in each of these views.
