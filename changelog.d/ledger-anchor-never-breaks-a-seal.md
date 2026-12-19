---
section: Changed
---

- **Anchoring no longer breaks a capsule's seal.** On a capsule sealed after it was anchored,
  `nova ledger anchor` and `attest-replay --anchor` rewrote files the seal covers, so the seal
  stopped verifying. They now exit 1 and write nothing; the existing checkpoint still verifies.
  No command re-seals a capsule: anchor it before sealing.
