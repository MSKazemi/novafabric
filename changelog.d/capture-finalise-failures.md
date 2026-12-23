---
section: Fixed
---

- **A failure while `nova capture` writes the capsule no longer leaves unredacted streams without
  saying so.** A full disk or Ctrl-C there now redacts the streams before exiting, or names the
  `nova doctor --recover` command when it cannot; a failed workload keeps its exit status. A first
  SIGTERM, SIGHUP or SIGQUIT in that window waits for the capsule to be finished.
