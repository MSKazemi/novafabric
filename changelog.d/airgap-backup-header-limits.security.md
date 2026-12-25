---
section: Security
---

- **The headers of an air-gap bundle and of a backup set are limited before they are read** (works today).
  Both are opened before their signature can be checked, and one small file could make the reader use
  hundreds of megabytes. `verify_airgap_bundle.py`, the Python `verify_bundle`, `nova backup verify`,
  `nova restore` and the list of backup sets now refuse an extended tar header over 1 MiB, more than 16 in a
  row, over 16 MiB of them together, and sparse entries. For a backup set, the limit on all of them together
  is 128 times the size of the file when that is more, so a set of any size stays restorable. The number of
  entries, and the size of the manifest of a backup set, are not limited.
- **An air-gap bundle that was cut off inside its compressed data is reported as unreadable** (works today).
  Both verifiers ended in a traceback.
