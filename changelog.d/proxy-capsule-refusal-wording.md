---
section: Fixed
---

- **A capsule a proxy wrote on its own is no longer described as a killed capture.**
  `nova api-proxy` and `nova mcp-proxy` outside `nova capture` write no `capsule.yaml`; the
  refusals of `validate`, `verify`, `replay`, `diff`, `cost estimate` and the other commands
  now say so.
