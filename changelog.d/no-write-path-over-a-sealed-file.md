---
section: Fixed
---

- **No write path rewrites a sealed file.** Database options (`--db`, `--db-path`, `--alias-db`,
  `--queue-db`, the `nova kg --path` and similar) could write into a file a capsule's seal covers,
  after which `nova verify` failed. They now exit 2 and write nothing. Directory options
  (`--output-dir`, `--dest`, `--session-dir`, `--home` and similar) are refused inside a sealed
  capsule, server requests that name such a write path answer 409, and the Python writers for
  comments, dataset facets, lineage and asset consumption raise `SealedCapsuleError`.
