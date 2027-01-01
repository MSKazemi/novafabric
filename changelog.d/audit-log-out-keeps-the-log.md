---
section: Fixed
---

- **`nova audit-log export --out` no longer empties the log it exports.** When `--out` named an
  audit log, the file was opened for writing before it was read, and its entries were lost.
  `export` and `tail` now exit 2 for either audit log, and `export` reports an output
  file that cannot be created instead of raising.
