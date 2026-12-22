---
section: Changed
---

- **A running server now refuses to create a second organization unless it was started with `--i-accept-shared-capsule-store`.** The capsule store is not partitioned by organization, and the server already refused to *start* with more than one organization without that flag; `POST /v0/orgs` did not apply the rule, so an administrator could create a second organization and the server would then refuse to restart. `POST /v0/orgs` now answers `409 shared_capsule_store_not_acknowledged` in that case. With the flag, behaviour is unchanged. [Server admin guide](docs/ops/server-admin-guide.md).
