---
section: Fixed
---

- **`nova rebuild-metadata-db --backend local`: the refusal names only backends that can run.** It no
  longer suggests `azure_blob` or `gcs`, which have no bucket setting yet.
