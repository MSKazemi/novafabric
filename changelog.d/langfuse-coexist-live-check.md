---
section: Added
---

- **The Langfuse live check runs one agent with both tools (experimental).** A tiny agent traced by
  Langfuse's own SDK runs under `nova capture`, with no connector: the check `coexist` compares the
  model and tool calls Langfuse lists with those of the capsule, verifies the capsule, repeats the
  run with Langfuse unreachable, and states that neither record holds the other's id. It is part of
  `integrations/langfuse/live/check.py`, which needs Docker; installing NovaFabric adds nothing.
