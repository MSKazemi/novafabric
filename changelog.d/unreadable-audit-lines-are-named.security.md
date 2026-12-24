---
section: Security
---

- **A damaged audit entry no longer brings a withdrawn seal bypass back (works today).** A bypass now counts only
  while the whole audit log verifies: one unreadable line, or a broken chain, may hide its `seal.bypass.abort`.
  `nova audit-log export` prints how many lines it could not read, and which; for the dashboard log nothing
  reported them. The dashboard audit and alerts pages skip a line past the JSON decoder's limits, with a warning,
  instead of failing. A comparison is not signed for an unsealed replay capsule while `novaseal.yaml` cannot be used.
