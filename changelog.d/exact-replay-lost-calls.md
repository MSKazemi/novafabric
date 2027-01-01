---
section: Fixed
---
- `nova replay --mode exact` and the MCP `replay_support` tool no longer call a run eligible when
  `capture-health.json` says a model or tool call was not recorded, or the report cannot be read.
  Before, only the gaps named in `capsule.yaml` and unreadable call lines were considered.
