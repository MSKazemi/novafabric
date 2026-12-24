---
section: Changed
---

- **An MLflow feedback import reads the capsule's scores and hashes the capsule once** (experimental). It did both again
  for every item it wrote. With 400 items, one measurement went from 4.1 s to 1.5 s of CPU time. The scores are read
  again when another writer changes them during the import, so the duplicate rule is the same.
