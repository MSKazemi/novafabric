---
section: Security
---

- **`nova server` audit records name the whole authenticated subject.** Role, organization,
  workspace, membership, service-account and offline-token records named the caller by the first
  eight characters of its subject, so different callers could look the same. Records written before
  the upgrade keep the short form and are not rewritten.
