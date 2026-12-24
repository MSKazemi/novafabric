---
section: Fixed
---

- **`nova server` no longer loads a run of any size into memory for an evidence export, a replay, a
  score or asset suggestions** (works today). A run over the limits a shared `nova serve` already has
  (60 MB of records, 100,000 calls, a 4 MB `capsule.yaml` by default) is answered 413
  `capsule_file_too_large`, and nothing is written. **If you export or replay larger runs through
  `nova server`, raise the `NOVA_SERVE_MAX_DIFF_*` variable the message names**, or use the `nova`
  command line, which has no such limit.
- **`nova server` lists are bounded and say so** (works today). Lineage blast-radius and provenance
  return at most 10,000 nodes, with `nodes_truncated`. The organization, workspace, service-account,
  role, API-key and webhook lists return at most 10,000 rows, with `truncated`. A capsule listing
  paged with an old offset cursor keeps only the page in memory.
