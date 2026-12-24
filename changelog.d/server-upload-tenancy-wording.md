---
section: Fixed
---

- **The docs and `nova serve` no longer send multi-tenant deployments to `nova server`.** An
  upload to `nova server` registers no run in the metadata store, because no credential it
  accepts carries a tenant, and its capsule store is shared. The `nova serve` refusal message,
  its `--help` text, the dashboard guide and the API reference now say that `nova server` is
  single-tenant today: run a separate deployment for each tenant. The
  [server admin guide](docs/ops/server-admin-guide.md#4-tenancy-and-isolation) describes the
  gap. Server behaviour is unchanged.
