---
section: Added
---

- **Rotate the key of a capsule's accountability ledger (experimental).** `nova ledger anchor
  --rotate-from <old.pem> --key <new.pem> --root-pubkey <first.pub>` appends a rotation line signed
  by the old key and anchors with the new one, and `nova ledger verify --root-pubkey <first.pub>`
  follows the rotations. A rotation is not a revocation: pass the new public key as `--pubkey` too,
  and read the limits in the [CLI reference](docs/cli-reference.md#ledger-key-rotation).
