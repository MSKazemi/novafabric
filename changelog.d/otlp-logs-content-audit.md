---
section: Security
---

- **A log ingest that stores bodies is now recorded** *(experimental)*. With
  `NOVAFABRIC_OTLP_LOGS_STORE_BODY` on, each `POST /api/otlp/v1/logs` that stores records appends
  one `otlp.logs.ingest.content_stored` entry to the dashboard audit log, with counts only, as
  trace ingest already does for the content it stores.
