---
section: Security
---

- **The export policy of `nova server` sees who asked for an evidence bundle.** The policy decision
  of an export over the API, and its audit entry, named `cli` instead of the authenticated subject.
  A custom policy that matches on the user now matches the caller.
