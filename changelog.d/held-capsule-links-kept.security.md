---
section: Security
---

- **A legal hold or WORM lock now keeps the links in a capsule, not only its files** (experimental).
  Output and directory options refuse a path that is a symbolic link in a held capsule, or that goes
  through one. Commands that pick a file name inside a directory you give them, such as
  `export-rocrate-science`, `export-annex-iv` and `export-examiner bagit`, no longer replace a file
  of a held capsule. Name a path outside the capsule. Not every write is checked, for example a
  database option such as `--db`, a session store, an appended log or a hard link: see [what a hold
  keeps](docs/cli-reference.md#what-a-hold-keeps).
