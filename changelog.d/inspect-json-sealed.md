---
section: Fixed
---

- **`nova eval import-inspect` now refuses a sealed capsule.** It exits non-zero and writes nothing,
  as the `.eval` archive importer already did. Before, it added scores and an import record that the
  seal does not cover. Import before sealing.
