---
section: Fixed
---

- OTLP ingest at the default capture level now also withholds numbers and booleans under a
  message, instruction or tool definition that a sender flattens into one attribute per member
  (`gen_ai.input.messages.0.parts.0.arguments.amount`, `gen_ai.prompt.0.content`). Capsules
  already ingested do not change.
