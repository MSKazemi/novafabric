---
section: Fixed
---

- **`--runner kubernetes` asks the pod how a failed workload ended before it deletes the Job.** The
  lookup ran after the delete, so the pod could already be gone and the exit code was then `1`. When no
  pod can say, the capsule now records `status: aborted` with `error.type: OutcomeUnknown` and says that
  exit code `1` is a placeholder, instead of `failure` as if the workload had exited 1. An evicted pod
  is named as evicted, and a reply from `kubectl` that is not UTF-8 no longer ends the capture without a
  capsule. Tested with a faked `kubectl`, not against a live cluster.
- **The guides no longer let a Kubernetes run pass for a full capture.** They say that the runner records
  no model or tool calls, that `env.lock` describes the machine that ran `nova` and not the pod, and that
  `outputs/stdout.txt` holds the container's stdout and stderr together, only from the latest log file.
