---
section: Fixed
---

- **The server's capsule list and a repeated knowledge-graph ingest now say when a capsule's
  seal does not verify.** `GET /v0/capsules` flags the item with `seal_invalid: true`.
  `/api/kg/ingest-all` names such capsules in `seal_invalid_runs`, including those an earlier
  call already ingested; it checks the 1,000 most recently changed sealed capsules and states
  the rest as `seal_unchecked_count`.
