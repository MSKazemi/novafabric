---
section: Fixed
---

- **The docs now say what a capsule stores for MCP tool calls.** The arguments, result and error text
  of each `tools/call` are stored in `tool-calls.jsonl` at every capture level, from the client hook and
  from `nova mcp-proxy`. The architecture, concepts and capture pages named only model messages. What is
  stored has not changed.
