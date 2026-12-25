---
section: Fixed
---

- **The multi-tenant refusal and `GET /api/doctor` now name the object store files that the storage
  routes read without a tenant** (experimental). Multi-tenant mode was already refused, and
  single-tenant use, the default, is unchanged.
