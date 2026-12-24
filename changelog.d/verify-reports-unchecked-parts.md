---
section: Fixed
---

- **`nova verify` fails when it cannot list a directory inside the capsule** (works today). Files
  added to such a directory were skipped silently: they were not listed as `not covered by the
  seal`, and `--strict` did not count them.
- **`nova ledger verify` names the `.jsonl` streams its checkpoint does not cover** (works today),
  for example one added after `nova ledger anchor`. The exit code does not change.
- **The dashboard ledger check says that no signature was verified** (works today). Its `OK` was
  structural only; `reasons` now says so, and names uncovered streams. Verify with
  `nova ledger verify --pubkey`.
