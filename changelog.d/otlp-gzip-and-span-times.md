---
section: Fixed
---

- **OTLP ingest accepts gzip.** `POST /api/otlp/v1/traces` and `/api/otlp/v1/logs` on `nova serve`
  refused a `Content-Encoding: gzip` body as invalid JSON. The 16 MiB cap applies to the
  decompressed bytes, which also count against `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES`. Another
  encoding is now a 415 that names it.
- **A malformed span time no longer imports as `success`.** The run is `partial` with
  `span_start_invalid` or `span_end_invalid` (a malformed end time is no longer called
  `span_end_missing`). A run with no start time is no longer dated at the import,
  after its own finish.
