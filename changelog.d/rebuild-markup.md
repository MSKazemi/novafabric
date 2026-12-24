---
section: Fixed
---

- **`nova rebuild-metadata-db` prints paths, warnings and error text literally (works today).** A value
  containing square brackets was read as terminal styling: text could disappear or the command could fail.
