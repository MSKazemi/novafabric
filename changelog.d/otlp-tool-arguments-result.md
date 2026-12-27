---
section: Fixed
---

- **A tool call imported over OTLP has the `arguments` and `result` its span reports**
  (experimental), at the capture levels that store content (`forensic`, `air_gapped`). They are
  taken from `gen_ai.tool.call.arguments` and `.result` when the value is an object or the JSON
  text of one, and the attributes stay under `otlp.unmapped`. Before, the tool record had neither
  field. Capsules already imported are not changed. So
  `nova diff` between an import made before and one made after shows such a tool call as changed.
