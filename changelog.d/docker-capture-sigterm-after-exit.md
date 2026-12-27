---
section: Fixed
---
- **A SIGTERM just after a `--runner docker` workload no longer loses the capsule.** Once
  the `docker run` client has exited, a first SIGTERM, SIGHUP or SIGQUIT waits until the
  capsule is written, then `nova capture` exits with the workload's status. It ended the
  process while the output was still being collected, with no `capsule.yaml`.
