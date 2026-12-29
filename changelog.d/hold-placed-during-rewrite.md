---
section: Fixed
---

- **A legal hold placed while a crypto-shred, a redaction, a schema migration, a recovery or a tenant
  key revocation was running no longer reports success for content that is then replaced or for a key
  that is then deleted.** Every crypto-shred (`nova pii erase`, the erasure routes,
  `nova retention apply`), `nova redact`, the redact route of `nova serve`, `nova migrate-schema`,
  `nova doctor --recover`, the commands that rewrite `capsule.yaml`, `nova pii dek-rows remove` and
  `revoke_tenant_kek`, and the key replay of `nova restore`, now read
  the holds again right before they write or delete, under the lock that capsule deletes already share
  with hold placement. A hold placed after their checks refuses the change; `nova hold create` and
  `POST /api/holds` wait for one that has started and say that they did. When the holds cannot be
  locked, nothing is changed; `POST /api/compliance/pii/erase` then answers 503. Stop running servers
  when you upgrade: an older process does not take the lock. The other commands that replace a file of
  a capsule still do not keep hold placement out.
