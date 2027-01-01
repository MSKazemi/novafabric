---
section: Fixed
---
- **The Inspect export no longer takes an older proxied capsule for one with lost calls.** Up
  to v0.129.0, `capsule.yaml` counted a call through `nova api-proxy` twice. Now that the call
  counts once, the surplus was read as lost calls and the token usage as unknown.
