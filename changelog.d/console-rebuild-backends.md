---
section: Fixed
---

- **The `rebuild-metadata-db` form and error text name only the backends that can run.** The
  console offered `azure_blob` and `gcs`, and the `--data-dir` error named them, although neither
  has a bucket setting yet.
