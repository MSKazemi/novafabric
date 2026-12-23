---
section: Fixed
---

- **`nova lineage emit-openlineage` says why it skips a capsule.** Every skip was reported as
  "no capsule.yaml", also for a manifest that cannot be parsed, is not a mapping or has no
  `run_id`. `GET /api/lineage/{run_id}/emit-openlineage` answered `ok` with 0 events for these;
  it now answers `ok: false` with the reason in `error`.
