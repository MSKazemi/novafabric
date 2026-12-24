---
section: Security
---

- **A password in the seal log location stays out of more messages (works today).** Messages that
  name a `NOVAFABRIC_SEAL_DB_PATH` or `merkle_db` now also mask the password of a DSN in quotes or
  after a leading space, and `password=…`; before, they showed it. `nova backup create` now names a
  log that a set leaves out, and shows its location only when it is a plain file path. A DSN in
  quotes is now refused instead of being taken for a file name.
