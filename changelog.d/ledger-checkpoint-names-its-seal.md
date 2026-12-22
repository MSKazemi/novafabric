---
section: Added
---

- **A ledger checkpoint on a sealed capsule names its seal (experimental).** `nova ledger anchor`
  now records the id of the capsule's seal inside the signed checkpoint, and `nova ledger verify`
  exits `3` for a checkpoint that names a seal the capsule does not carry, such as a `.ledger/`
  copied from another capsule. Older checkpoints and unsealed capsules are unchanged. `.ledger/`
  is still not covered by the seal, and `nova verify --strict` reports it unless given the ledger
  signer's key (`--ledger-pubkey`).
