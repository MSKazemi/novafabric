---
section: Fixed
---
- **A cut pod log no longer narrows what else is incomplete.** When the Kubernetes job had more
  than one pod, or its log could not be read, and the log was also over the cap, only `stdout`
  was marked incomplete. Both streams are.
