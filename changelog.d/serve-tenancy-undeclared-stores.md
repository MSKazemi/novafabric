---
section: Fixed
---

- **The multi-tenant refusal and `GET /api/doctor` now name 19 more stores that cannot be scoped by
  tenant** (experimental), among them role assignments, the content search index, backup sets, the
  seal log, subject keys, and the webhook, usage and SCIM stores of `nova server`. Multi-tenant mode
  was already refused, and single-tenant use, the default, is unchanged.
