---
section: Fixed
---

- **`GET /api/cost/report` no longer reads as a cost of 0 after `NOVA_COLLECTOR_TENANT` is set**
  (experimental). A DuckDB evidence store filled up to v0.122.0 holds its calls under the tenant
  `default`. Their number is now in `aggregate.notes.default_tenant_calls`. They can belong to
  another tenant, so they are not added to the total; when they are the only calls in the window,
  `cost_usd` is `null` with the reason.
