---
section: Fixed
---

- **The DuckDB and ClickHouse accumulators read the events that capture writes (experimental).**
  An Event Envelope v1, which `nova capture --emit-spool` sends, was stored under the tenant
  `default`, at the time of ingestion, without its model, tool or tokens, and without a warning. Its
  calls were in no report. Both now read its own tenant, time, model, tool and tokens, and a report
  counts `ModelCallCompleted` and `ModelCallFailed` as model calls.
- **An event that names no tenant is no longer counted for `default`.** It is stored under the
  tenant `(unknown)`, with a warning, and is in no tenant's usage or cost. This also applies to flat
  events and lineage edges written directly to an accumulator without a `tenant`, and to every event
  of `nova capture --emit-spool`, which has no tenant setting. `/api/cost/report` gives the number
  of model calls left out as `aggregate.notes.unknown_tenant_calls`.
- **`POST /capsule` refuses an event whose `tenant_id` names another tenant** with `403`, as it did
  for `tenant`. It was stored for the caller's tenant.
- **Rows stored before are not changed.** The collector reference says how to find them and how to
  fill a new database from the event stream.
