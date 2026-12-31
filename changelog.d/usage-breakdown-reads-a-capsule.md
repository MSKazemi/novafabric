---
section: Fixed
---

- **`nova cost usage-breakdown` reads a capsule.** It accepted only a JSON file, while capture
  writes the usage totals to `capsule.yaml`. It now accepts a capsule directory or a
  `capsule.yaml` file as well, and a file that is not UTF-8 text is reported instead of raising.
