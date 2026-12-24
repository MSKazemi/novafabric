---
section: Added
---

- **Rotate the key of a capsule's accountability ledger (experimental).**
  `nova ledger anchor --rotate-from <old.pem> --key <new.pem> --root-pubkey <first.pub>` appends a
  rotation line signed by the old key and anchors with the new one, and
  `nova ledger verify --root-pubkey <first.pub>` follows the rotations. A rotation is not a revocation: the old key can remove it and everything after it,
  and a copy of the capsule from before it can be put back. `--root-pubkey` alone catches
  neither; also pass the new public key as `--pubkey`. A rotation line can be moved to another
  capsule checked against the same root: into any unsealed one, and past `nova ledger verify` into
  a sealed one whose seal was swapped or remade. `--pubkey` without `--root-pubkey` does not check
  attestation lines. The keys
  are static PEM files, so there is no forward security.
  A rotation line cut short by a killed write is refused, and the CLI reference says how to recover.
  [CLI reference](docs/cli-reference.md#ledger-key-rotation).
