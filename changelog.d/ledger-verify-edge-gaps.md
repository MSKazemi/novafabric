---
section: Fixed
---

- **`nova ledger verify` now checks the value of a local anchor.** A `checkpoint.json` whose
  anchor has `method: none` and a wrong or missing `anchored_value` passed; it now exits `9`.
  Checkpoints as written by `nova ledger anchor` still verify.
- **Bundle verification no longer matches a redaction statement against a missing
  `chain_hash`.** A proof with no `chain_hash` matched a signed empty digest; it now fails.
