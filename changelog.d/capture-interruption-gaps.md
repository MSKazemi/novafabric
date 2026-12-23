---
section: Fixed
---

- **`nova capture` no longer loses the run or leaves the workload behind in four interruption cases.**
  A project lock file that cannot be read (or is a directory or FIFO) no longer stops
  finalisation: the workload's exit code is kept and `env.lock` is marked `best-effort`.
  SIGQUIT (Ctrl-\) is now forwarded like SIGTERM. If the output readers cannot start, the
  workload is stopped and recorded as failed, not as never started. A signal that arrives just
  as the workload ends still finalises the capsule.
