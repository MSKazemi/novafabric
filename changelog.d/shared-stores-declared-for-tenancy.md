---
section: Fixed
---

- **The multi-tenant refusal and `GET /api/doctor` name more shared stores.** Among them: the
  filesystem capsule store of `nova server`, erasure receipt files, the lineage removed with a run,
  the event spool, what a server process holds in memory (evidence export records, replay progress,
  device sign-in codes, webhook deliveries), and the signing and content digest keys. They also name
  two places where a store that records a tenant is used without it: `GET /api/runs/cost-summary`
  and a local run delete. Single-tenant use, the default, is unchanged, and multi-tenant mode was
  already refused.
