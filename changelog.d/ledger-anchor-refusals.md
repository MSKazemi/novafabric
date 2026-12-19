---
section: Changed
---

- **`nova ledger anchor` and `attest-replay --anchor` refuse an `attestations.jsonl` line that
  carries no signature.** Lines written before lines were signed cannot be re-anchored. Nothing is
  written, and the existing checkpoint still verifies the lines it was made over
  (`nova ledger verify`).
- **They also refuse a line signed by a different key.** Anchor with the key that signed the
  lines. The refusal names that key's id, and the existing checkpoint still verifies.
