---
section: Fixed
---

- **A warm-daemon capture that fails or is stopped while its capsule is written now exits as a
  direct `nova capture` does.** A failed workload keeps its status instead of `1` with "daemon
  closed the connection", and the worker no longer ignores SIGTERM. A first cancel request
  (Ctrl-C, SIGTERM or a disconnect of `novacap`) waits for the capsule, however long the secret scan
  takes; before, the worker was SIGKILLed 15 s later with the streams unredacted. A second Ctrl-C or
  SIGTERM during that write ends it at once.
