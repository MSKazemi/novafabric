---
section: Added
---

- **Rotate the key of a capsule's accountability ledger (experimental).**
  `nova ledger anchor --rotate-from <old.pem> --key <new.pem> --root-pubkey <first.pub>` appends a
  rotation line signed by the old key and anchors with the new one, and
  `nova ledger verify --root-pubkey <first.pub>` follows the rotations. A rotation is not a revocation: the old key can remove it and everything after it,
  and a copy of the capsule from before it can be put back. `--root-pubkey` alone catches
  neither; also pass the new public key as `--pubkey`. On a sealed capsule the rotation line is
  signed for that seal; on an unsealed one it can be copied to another copy of the same run. The keys
  are static PEM files, so there is no forward security.
  [CLI reference](docs/cli-reference.md#ledger-key-rotation).
