---
section: Fixed
---

- **Records written by OTLP trace ingest follow the record schemas where the span says enough**
  (experimental). Each call now carries `schema_version`, `semconv_version` (model calls) and
  `parent_span_id`, and a finish reason spelled `tool_call`, `tool-calls` or the like is stored as
  the schema's value. The model-call and tool-call schemas gain optional properties for what ingest
  already wrote. A required field the span does not report is still left out.
