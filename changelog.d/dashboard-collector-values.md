---
section: Fixed
---

- **The collector status no longer invents a spool lag of 0 or shows a running total as a rate.**
  `GET /api/infra/collector` returns `null` for a `spool_lag` the health file does not report, and
  returns the metrics counter as `events_processed_total` instead of `events_per_sec`.
