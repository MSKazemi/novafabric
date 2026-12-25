---
section: Added
---

- **OTLP trace ingest names a schema version it does not know.** The `schemaUrl` of a scope block
  was not read. A capsule now lists in `metadata.otlp.schema_urls_unknown` any URL other than
  `https://opentelemetry.io/schemas/1.30.0`, and counts in
  `metadata.otlp.schema_url_missing_spans` the spans that state none. The import is not refused
  and the run's status does not change. The HTTP response of `POST /api/otlp/v1/traces` repeats
  both as `schema_urls_unknown` and `schema_url_missing_spans` when they apply (experimental).
