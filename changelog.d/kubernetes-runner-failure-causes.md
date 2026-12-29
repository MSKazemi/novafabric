---
section: Fixed
---

- **The Kubernetes runner no longer gives different causes the same answer.** A command the image
  cannot start is recorded as not started (exit 127), not as a workload that exited 128. A run whose
  Job status was never read says that completion is not known. A Job that never had a pod says so.
  A refused pod lookup is reported with its reason, not as a missing pod. Output read from one of
  several pods is marked incomplete.
