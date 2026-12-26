---
section: Fixed
---

- **A model call imported from OTLP with its content stored now has the record's message fields**
  (experimental). At `forensic`/`air_gapped`, `gen_ai.input.messages` and `.output.messages`
  also fill `gen_ai.request.messages` and `gen_ai.response.choices` when every message converts
  in full and the record stays within the readers' line limit, so such a record can pass `model-call.schema.json`. The default level stores nothing
  new.
