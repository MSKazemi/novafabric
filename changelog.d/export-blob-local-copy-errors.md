---
section: Fixed
---

- **`nova export-blob`: a local copy that cannot be written no longer hides the result.** When `--out`
  or `--public-key-out` cannot be written, the command still prints the export summary and any
  incomplete-batch or WORM errors, then names the file and exits 2. Before, it printed only the path error.
