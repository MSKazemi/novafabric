---
section: Fixed
---

- OTLP ingest at the default capture level now also withholds numbers, booleans and short labels
  under `gen_ai.tool.arguments`, `gen_ai.tool.result` and the arguments or result of a flattened
  tool or function call (`gen_ai.completion.0.tool_calls.0.arguments` and its members). Capsules
  already ingested do not change.
