---
section: Fixed
---

- **`novafabric server` no longer ends valid event streams when many re-check their credential
  at once.** With more than four streams open, a write that changed a key or a role could end
  streams whose access had not changed. A re-check now waits for a free thread within its
  5-second limit. The operator guide states how long taking access away can take: one re-check
  interval plus 10 seconds at most (25 seconds by default).
