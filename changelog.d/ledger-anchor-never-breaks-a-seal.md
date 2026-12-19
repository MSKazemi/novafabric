---
section: Changed
---

- **Anchoring no longer breaks a capsule's seal.** On a capsule sealed after it was anchored,
  `nova ledger anchor` and `attest-replay --anchor` rewrote files the seal covers, so the seal
  stopped verifying. They now exit 1 and write nothing; the existing checkpoint still verifies.
  Such a capsule cannot be anchored again: no command re-seals a capsule. (If the seal covers
  only `attestations.jsonl`, `nova ledger anchor` still works.) A capsule sealed by
  `nova capture` is anchored afterwards as before.
