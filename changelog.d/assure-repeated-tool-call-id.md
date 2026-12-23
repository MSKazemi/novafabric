---
section: Fixed
---

- **`nova assure` no longer passes LLM05 when two tool-call records share a `tool_call_id`.** An
  id is unique within a capsule, so the check now fails, says how many ids repeat, and the command
  exits `1`. NovaFabric's own capture writes a new id for every record. If another tool writes
  `tool-calls.jsonl` for you, give each record its own id.
