---
section: Fixed
---

- **`nova mcp scan` and `nova mcp risk-report` read more of each tool's text** (works today): the
  prompt-injection rule now also checks `title`, `annotations.title` and the descriptions in
  `outputSchema`, and an `outputSchema` nested too deeply makes the scan incomplete (exit 2). A
  manifest that passed before can now report a finding.
- **Lost MCP proxy and Google ADK records are now counted** (works today): an elicitation record
  the proxy cannot write, and an ADK invocation that runs uncaptured because its capture failed or
  too many were in flight, are logged and counted instead of disappearing.
- **The Tasks extension digest is taken over the redacted value** (experimental), like the other
  digest of the same record.
