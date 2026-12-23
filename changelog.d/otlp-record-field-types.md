---
section: Fixed
---

- **OTLP trace ingest keeps model-call fields to their schema types.** A span attribute of the wrong
  type is no longer written under the typed field's name: it is carried under `otlp.unmapped`, or
  described under `otlp.content_withheld`, as non-numeric token usage already was. A tool span with
  no name is recorded as `unknown` instead of with an empty `tool_name`.
  A `NaN` or infinite request parameter is one such case: at the default capture level the capsule
  keeps its length and keyed digest, no longer the string under the parameter's name.
