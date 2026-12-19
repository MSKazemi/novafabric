---
section: Security
---

- **The accountability ledger no longer signs a checkpoint over files a capsule's seal does not
  cover, or over attestation lines its key did not sign.** `nova ledger anchor` had no seal check,
  and `attestations.jsonl` lines were unsigned, so a planted line was chained into the signed
  checkpoint. `attest-replay --anchor` now signs each line it appends. Behaviour changes:
  `nova ledger anchor` exits 2 on a broken seal and 1 on a file added after sealing or a seal made
  before per-file digests; it and `attest-replay --anchor` exit 1, writing nothing, when a line is
  unsigned, signed by another key or copied from another capsule. A capsule anchored before this
  change holds unsigned lines and cannot be anchored again; its checkpoint still verifies.
