---
section: Changed
---
- A policy-denied evidence export on `POST /v0/evidence` and on the dashboard's
  `POST /api/evidence/{run_id}` now answers 403 with fixed text. It answered 500
  before.
