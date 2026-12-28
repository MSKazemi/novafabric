---
section: Fixed
---

- **A legal hold placed while a redaction, a schema migration or a tenant key revocation was running
  no longer reports success for content that is then replaced or for a key that is then deleted.**
  `nova redact`, the redact route of `nova serve`, `nova migrate-schema` and `revoke_tenant_kek` now
  read the holds again right before they write or delete, under the lock that capsule deletes already
  share with hold placement. A hold placed after their checks refuses the change; `nova hold create`
  and `POST /api/holds` wait for one that has started and say that they did. When the holds cannot be
  locked, nothing is changed. Stop running servers when you upgrade: an older process does not take
  the lock. Crypto-shredding, `nova doctor --recover`, and the other commands that replace a file of a
  capsule still do not keep hold placement out.
