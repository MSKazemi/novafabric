---
section: Fixed
---
- **`nova api-proxy` refuses a parent span id its records cannot hold** (works today). `--span-id`
  or `NOVAFABRIC_SPAN_ID` with anything but 16 hex characters exits 2 before a capsule is created,
  as in `nova mcp-proxy`; every record of such a session failed `nova validate`. A listen address
  that is in use, needs privileges or does not resolve is one line with exit 1, and an upstream
  file the system cannot run is one line with exit 126 in `nova mcp-proxy`; both were tracebacks.
