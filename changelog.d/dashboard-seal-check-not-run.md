---
section: Fixed
---

- **The dashboard no longer shows a transparency-log check that never ran as failed.** For a seal
  with no inclusion proof and no available log, the run's Integrity panel and the Seal tab now say
  "not checked" and why, as `nova verify` does not fail on it. The Seal tab's offline command now
  reads `nova verify <capsule_dir>`; it used to offer the run id, which the command does not take.
