---
section: Fixed
---

- **An A2A call that raises is recorded as `failure` when it raises** (works today), not as
  `partial` when the calling task ends, so your later model calls are no longer filed into its
  capsule. `error.type` is the exception's class; its message is kept only at a payload capture
  level. A cancelled call is `partial` with `cancelled`. Your call raises the same exception.
