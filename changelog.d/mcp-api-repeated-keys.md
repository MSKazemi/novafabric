---
section: Security
---

- **`POST /api/mcp/scan` and `POST /api/mcp/risk-report` now refuse a JSON body with a repeated
  key** (`422`), as the CLI now does for a manifest file. Before, one value silently replaced the
  other before the scan. The dashboard's MCP panels parse pasted text in the browser first, so
  this check does not see repeats there.
