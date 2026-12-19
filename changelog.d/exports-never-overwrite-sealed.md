---
section: Fixed
---

- **`nova energy attest` and `nova export-c2pa` no longer break a seal.** Both could write over a
  file the seal covers (job-level energy receipts, the provenance marker of
  `nova capture --mark-provenance`, or any capsule file named by `--output`), after which
  `nova verify` failed. They now refuse with exit 2 and write nothing. `nova export-c2pa --output`
  outside the capsule still works.
