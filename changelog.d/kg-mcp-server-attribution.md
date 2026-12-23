---
section: Fixed
---

- **The knowledge graph no longer credits an agent with an MCP server only another agent used.**
  `nova kg query` and `/api/kg/agents/{id}/edges` list the servers the agent's own calls named.
  Calls ingested earlier are marked with `inferred_call_count`; run `nova kg ingest` on those
  capsules again to resolve them. Reading a zipped capsule through the event consumer no longer
  yields a model call twice. A model call that left only transport records is now counted once
  in the graph instead of being dropped.
