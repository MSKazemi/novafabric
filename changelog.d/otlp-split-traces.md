---
section: Added
---

- **OTLP trace ingest can write one capsule per trace (experimental).** Start `nova serve` with
  `NOVA_OTLP_SPLIT_TRACES=1` and `POST /api/otlp/v1/traces` gives each `traceId` its own capsule,
  up to 32 traces per request. It is off by default and a request cannot turn it on. The response
  now always carries a `capsules` list when a capsule is written; with the setting on, `capsule_id`
  is only the first written one, and a capsule that could not be written is listed with a null
  `capsule_id` and a `write_error` in a 200 response. A split request takes longer, because each capsule is scanned and sealed on
  its own: see the user guide before raising batch sizes.

  Known limit: with sealing on, each trace is sealed separately, so a request with many traces is slow
  (about 11 s median for 32 traces on a 32-vCPU server in our test, sequential requests). OTLP exporters
  time out after 10 s by default; send smaller batches or raise `OTEL_EXPORTER_OTLP_TIMEOUT`.
