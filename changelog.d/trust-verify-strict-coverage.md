---
section: Changed
---

- **`nova verify --strict` and files the seal does not cover** (works today). `--strict` now exits 1
  when a capsule holds a file its seal does not cover, or was sealed before per-file digests
  (claim `files-not-covered`). Plain `nova verify` is unchanged: it lists them and exits 0. Files
  under `.seal/` that are not part of the seal are now listed too.
