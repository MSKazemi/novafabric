---
section: Added
---

- **`nova ledger anchor` and `nova evidence attest-replay --anchor` accept `--root-pubkey <pem>`
  (experimental).** The `attestations.jsonl` lines are then checked against a key you hold outside
  the capsule, which can hand trust to a new key with a signed rotation line; a retired key's later
  lines are refused. No command writes a rotation line yet. An empty or unreadable key file exits
  `1`. Without the option behaviour is unchanged. [CLI reference](docs/cli-reference.md#nova-ledger-anchor).
