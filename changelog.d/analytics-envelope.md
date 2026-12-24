---
section: Fixed
---

- **The DuckDB and ClickHouse accumulators read the events that capture writes (experimental).**
  An Event Envelope v1, which `nova capture --emit-spool` sends, was stored under the tenant
  `default`, at the time of ingestion, without its model, tool or tokens, and without a warning. Its
  calls were in no report. Both now read its own tenant, time, model, tool and tokens, and a report
  counts `ModelCallCompleted` and `ModelCallFailed` as model calls.
- **An event is never counted for a tenant it may not belong to (experimental).** An event whose
  tenant is not known, or on which two sources differ, is stored under the tenant `(unknown)`, with a
  warning, and is in no tenant's usage or cost. `/api/cost/report` gives the number of such model
  calls as `aggregate.notes.unknown_tenant_calls`. An accumulator called directly with an event or
  edge without a `tenant` does the same; it used to store `default`.
- **An install with one tenant reports its captured calls without a setting on the hosts that
  capture.** `NATSJetStreamConsumer` and `EventQueueConsumer` store an event that names no tenant for
  `NOVA_COLLECTOR_TENANT`, else `default`, and the DuckDB cost report of `nova serve` is that of the
  same tenant. For several tenants on one stream, set `NOVAFABRIC_SERVE_TENANCY=multi` for the
  consumer: nothing is assumed then.
- **`ClickHouseAccumulator.aggregate_cost_report` takes an optional `tenant`.**
- **`POST /capsule` refuses an event whose `tenant_id` names another tenant** with `403`, as it did
  for `tenant`. It was stored for the caller's tenant.
- **Rows stored before are not changed.** The collector reference says how to find them and how to
  fill a new database from the event stream.
