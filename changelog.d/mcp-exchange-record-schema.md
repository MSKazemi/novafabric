---
section: Fixed
---

- **MCP exchange records satisfy the tool-call record schema.** The records of an elicitation, sampling or
  roots exchange in `tool-calls.jsonl` (`kind: mcp`) were rejected by `tool-call.schema.json`, which asked them
  for tool-call fields and did not know their own. The schema now describes them as records of their own, with
  optional new properties. Tool-call records are validated as before, and existing capsules need no change. A
  schema copy taken from an earlier release still rejects these records.
