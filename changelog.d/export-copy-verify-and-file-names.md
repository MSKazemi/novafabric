---
section: Fixed
---

- **`nova verify` on an export manifest checks the folder the manifest is in.** It read the
  destination recorded in the manifest while that folder existed, so a damaged copy of an export
  could be reported `VALID`. It now reads that destination only when you name it with `--dest`, prints
  where it read the blobs from, and says when a blob is a symbolic link to bytes held elsewhere,
  which `--strict` now refuses.
  Upgrade step: to verify a manifest that has no blobs beside it (an `export-blob --out` copy, or a
  manifest fetched alone from S3), add `--dest <the export destination>`.
- **A file whose name holds `:` or `\` can be imported again.** `nova import` and
  `nova session verify-bundle` / `import` refused such a name on Linux and macOS although the export
  had accepted it. On Windows, where both are path syntax, they are still refused.
