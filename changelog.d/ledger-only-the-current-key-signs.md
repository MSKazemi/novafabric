---
section: Changed
---

- **A ledger whose key was rotated accepts only the current key** (experimental). With `--root-pubkey`,
  `nova ledger anchor` and `nova evidence attest-replay --anchor` now refuse any other `--key`,
  including on a capsule without attestation lines, where the current key is the root. A
  `--root-pubkey` file that holds no Ed25519 public key is refused. `attest-replay --anchor` no
  longer appends a line for a key that was rotated away. `nova ledger verify --root-pubkey` exits
  `3` when `attestations.jsonl` has lines and the checkpoint signs no head for them.
- **An anchor that cannot write `.ledger/` now says so and writes nothing**, instead of stopping
  with a traceback after `attest-replay --anchor` had appended its line.
- **`attest-replay --anchor` now signs the manifest's `run_id` into its line**, not the capsule
  directory's name. Lines already written stay valid.
- **A key-rotation line without `prior_sha256` is now refused.** v0.121.0 and v0.122.0 could write
  such a line through the library, not through any command. A capsule that holds one cannot be
  anchored again; its existing checkpoint still verifies with `nova ledger verify --pubkey`.
