---
section: Added
---

- **`nova migrate-schema` leaves an audit entry** (experimental). Each capsule it changes gets one
  `capsule.rewrite` entry in the hash-chained audit log, with the changes and the SHA-256 of the
  manifest it replaced. If the log cannot take the entry, the capsule is not changed and is reported
  as failed.
