---
section: Changed
---

- **A ledger whose key was rotated accepts only the current key.** With `--root-pubkey`,
  `nova ledger anchor` and `nova evidence attest-replay --anchor` now refuse any other `--key`,
  including on a capsule without attestation lines, where the current key is the root. A
  `--root-pubkey` file that holds no Ed25519 public key is refused. `attest-replay --anchor` no
  longer appends a line for a key that was rotated away.
- **A key-rotation line without `prior_sha256` is now refused.** v0.121.0 and v0.122.0 could write
  such a line through the library, not through any command. A capsule that holds one cannot be
  anchored again; its existing checkpoint still verifies with `nova ledger verify --pubkey`.
