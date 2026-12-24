---
section: Fixed
---

- **An import or a targeted ingest no longer takes over another run's index row.** A capsule whose
  `capsule.yaml` claimed an existing `run_id` replaced that run in the runs index through
  `nova import`, `nova ingest-capsule`, `POST /api/ingest-capsule` and the watchdog watcher. The
  run now keeps its row: the import reports it under `reindex`, the command exits 1 and the API
  answers 409.
- **`nova import` no longer counts a member without a `capsule.yaml` as imported.** The member is
  `failed` (exit 6) and nothing is added to the store for it.
