---
section: Fixed
---

- OTLP import: `gen_ai.request.messages` or `gen_ai.response.choices` sent as text, or in a shape the
  model-call schema does not accept, is no longer written under that name, which made the record fail
  the schema. The value stays on the record under `otlp.unmapped` as sent, and JSON text of an accepted
  list is also written as the field. This applies when content is stored (`--content full`).

  An empty `gen_ai.operation.name` no longer makes the record invalid either: it is handled like any
  other value of a wrong type, and the record names `chat` as it does when a span sends none.
