---
section: Fixed
---

- **A mocked replay serves a tool call whose URL holds a key of a known kind** (works today). At the `forensic` capture
  level a call such as `fetch("/cb?token=ghp_…")` was refused as one *not with these arguments* although nothing had
  changed: the capsule named the masked key `github-token` and the replay `url-credential`. Both now use the name of the
  key's own rule. A capsule written before this release still has the difference: capture that run again.
