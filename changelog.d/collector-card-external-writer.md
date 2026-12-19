---
section: Fixed
---

- **The dashboard's collector card now says what it reads.** Nothing in NovaFabric writes the
  collector health file, and the shipped collector binary exports no metrics endpoint, so the card
  shows a collector only when your own tooling writes that JSON file; it now says so, and no longer
  suggests that installing the binary produces a status. `GET /api/infra/collector` no longer falls
  back to a metrics endpoint: that fallback read two metric names (`nova_spool_queue_depth`,
  `nova_events_processed_total`) the collector never exports, so it could not succeed against it.
  A health file written by an external tool is read exactly as before. The response field and the
  variable that fed that fallback are deprecated, not removed (see the Deprecated entry).
