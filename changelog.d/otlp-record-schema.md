---
section: Fixed
---

- **Records written by OTLP trace ingest follow the record schemas where the span says enough.**
  Each call now carries `schema_version`, `semconv_version` (model calls), `parent_span_id` (the
  capsule's ingest span) and, on tool calls, the fields whose value may be `unknown` or null. A
  finish reason spelled `tool_call`, `tool-calls` or the like is stored as the schema's value,
  with what was sent kept in `extensions`. The model-call and tool-call schemas gain optional
  properties for what ingest already wrote (`otlp.*`, `novafabric.mapping_version`,
  `gen_ai.tool.*`, `gen_ai.input.messages`, `gen_ai.output.messages`,
  `gen_ai.system_instructions`) and for `gen_ai.request.choice.count`, which native capture also
  writes. A required field the span does not report is still left out. The agent graph of an
  imported run now places its calls under the ingest span, so it no longer notes each model call
  as having no parent; exported parent links are still not kept.
