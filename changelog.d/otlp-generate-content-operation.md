---
section: Fixed
---

- **A `generate_content` model call passes the model-call schema.** OTLP ingest keeps the
  OpenTelemetry operation name `generate_content` as sent (Google GenAI instrumentations use
  it), but the schema's `gen_ai.operation.name` list did not have it. The value is added; no
  other value changes and existing capsules still validate. A validator from an earlier release
  rejects a record with this value.
