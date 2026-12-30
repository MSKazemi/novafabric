---
section: Changed
---

- **An imported model-call record may leave out what its source did not report** (experimental). On a record
  that carries a non-empty `novafabric.mapping_version`, `model-call.schema.json` no longer requires
  `started_at`, `finished_at`, `duration_ms`, `gen_ai.system`, `gen_ai.request.model`,
  `gen_ai.response.model`, `gen_ai.request.messages` or `gen_ai.response.choices`, so records from OTLP trace
  ingest validate. Every other record needs them as before, and every record that validated before still does.
  Absent means unknown, never empty or zero. The mark is not proof that a record was imported.
- **An imported model-call record may carry any operation name** (experimental). On a record with a
  non-empty `novafabric.mapping_version`, `gen_ai.operation.name` is kept as the source sent it, such as
  `general`, and passes the schema. Every other record needs one of the listed names, as before.
