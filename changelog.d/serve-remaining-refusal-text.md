---
section: Security
---

- **The remaining `nova serve` and `nova server` refusals that could quote a server path, an OS or
  library error, subprocess output or a policy's reason now answer with fixed text.** Status codes
  and error codes are unchanged; the detail is in the server log under the error reference. A
  blocked capsule deletion no longer lists server file paths in `error.details`, and a promotion
  denied by policy shows a rule id (`policy.denied`, `policy.engine_missing`, ...). A refused score
  correction quotes at most 64 characters of a `score_id`, `supersedes` or score name.
