---
section: Fixed
---

- **`nova export-blob`: a local copy that cannot be written is reported.** When `--out` or
  `--public-key-out` cannot be written, the command prints the summary, names the file and exits 1,
  where it ended with a traceback after the export had already succeeded.
