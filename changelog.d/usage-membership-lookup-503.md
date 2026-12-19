---
section: Changed
---

- **The usage listing and export of `nova server` answer 503 `registry_unavailable` when the
  caller's workspace memberships cannot be read.** Before, the answer was 200 with no rows, which
  reads as "no usage".
