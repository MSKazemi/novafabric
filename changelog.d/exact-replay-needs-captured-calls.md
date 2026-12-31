---
section: Fixed
---
- `nova replay --mode exact` and the MCP `replay_support` tool no longer call a run eligible when
  its capsule says model or tool calls may not have been captured, for example
  `wire_capture: not-reported`. The empty call stream had no unseeded call to report. The new
  blocker code is `calls_not_captured`.
