---
section: Security
---

- **A credential in a prompt or skill reference no longer reaches the log.** When `record.asset` or
  `record.skill` could not resolve a reference, the warning quoted it as given. Credentials that the
  secret rules recognise are now redacted there too. The capsule was already redacted when it was
  finalized.
