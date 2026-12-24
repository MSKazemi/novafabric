---
section: Security
---

- **A long name in an imported OTLP trace is redacted before it is cut to 256 characters**
  (experimental). This covers guardrail names and categories, tool names and agent names, where a
  secret lying across the limit could be stored in part. Traces imported earlier are not changed.
