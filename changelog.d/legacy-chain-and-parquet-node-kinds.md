---
section: Fixed
---

- **A metadata rebuild that skips a legacy nested chain is no longer reported as done.** Commits of
  a chain whose tenant or run id holds `/` are not rebuilt; `nova rebuild-metadata-db` now prints
  `Incomplete` and exits 1, and the API route answers `ok: false` (works today).
- **The Parquet lineage format keeps node kinds.** Asset and artifact endpoints used to read back as
  run nodes. Two optional columns, `source_node` and `target_node`, hold the whole endpoint; files
  without them still load as before (works today).
