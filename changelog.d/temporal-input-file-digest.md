---
section: Added
---

- **A capsule imported from a Temporal history names its input file** (experimental).
  `metadata["temporal.input_file_digest"]` is a keyed digest of the file's bytes, so two imports of
  the same file on one installation can be recognised. See
  [the command](docs/cli-reference.md#nova-capsule-import-temporal-source-experimental).
