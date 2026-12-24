---
section: Changed
---

- **The model-call schema accepts a token count that is left out openly** (works today).
  `gen_ai.usage.input_tokens` or `gen_ai.usage.output_tokens` may be absent when `nova.usage`
  is present and does not state that count, as on records OTLP ingest writes for a span that
  reports none. Every other record still needs both, and no record that was valid is refused.
  A reader using an earlier copy of the schema still requires both counts.
