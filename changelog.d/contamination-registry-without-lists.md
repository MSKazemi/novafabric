---
section: Fixed
---

- **`nova eval contamination-check` refuses a registry with neither list.** A `--registry` file
  with a misspelled key (or `{}`) loaded as an empty registry, so every dataset passed. It is now
  a usage error (exit `2`).
