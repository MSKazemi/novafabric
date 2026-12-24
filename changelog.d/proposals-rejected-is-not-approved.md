---
section: Fixed
---

- **A signed rejection is no longer listed as an approval.** `GET /v0/seal/{capsule_id}/proposals`
  and `GET /api/seal/{capsule_id}/proposals` set `has_approval` for any signed decision, so the Seal
  tab showed a rejected proposal as Approved. `nova seal verify` already refused it.
