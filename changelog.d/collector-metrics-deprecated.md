---
section: Deprecated
---

- **`events_processed_total` in `GET /api/infra/collector` and `NOVA_COLLECTOR_METRICS_URL`.** Neither
  ever returned real data, because the collector exports no such metric. The field is now always
  `null` (it is marked `deprecated` in the API description) and the variable is ignored: setting it
  logs one warning per process. Both are removed in a future minor release.
