---
section: Added
---

- **`nova redact` leaves an audit entry** (experimental). Each run that changes a capsule appends one
  `capsule.rewrite` entry to the hash-chained audit log, with the files it redacted, the proof it
  replaced and where a removed seal was moved. If the log cannot take the entry, the capsule is not
  changed (exit 1).
