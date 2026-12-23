---
section: Fixed
---

- **A warm-daemon capture that fails or is stopped while its capsule is written now exits as a
  direct `nova capture` does.** A failed workload keeps its status instead of `1` with "daemon
  closed the connection", and the worker no longer ignores SIGTERM: a first one waits for the
  capsule, a second ends it.
