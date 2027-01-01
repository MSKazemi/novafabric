---
section: Fixed
---

- **The console no longer calls an unevaluated policy check a `DENY`** (experimental). With no
  registered policy, a sandbox that cannot start, a timeout or an evaluation error it says
  `NOT EVALUATED` (still treated as a denial), and a test run that did not start reads `not run`
  instead of `fail`.
