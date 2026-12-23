---
section: Fixed
---

- **The Kubernetes and LSF runners report the workload's exit code instead of `1` for every
  failure.** Kubernetes reads it from the workload container, and records an out-of-memory or signal
  kill as `aborted`; LSF asks `bjobs -o exit_code`. Both fall back to `1` when the cluster does not
  say. Tested with a faked `kubectl` and `bjobs`, not against a live cluster.
