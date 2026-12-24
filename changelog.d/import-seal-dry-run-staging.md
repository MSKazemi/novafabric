---
section: Fixed
---

- **`nova import` refuses a capsule whose own seal is broken.** A capsule altered after sealing and
  then exported imported as good. The member is now `failed` (exit 6); unsealed capsules import as
  before. Export such a capsule again from an unaltered copy.
- **`nova import --dry-run` now runs the same member checks as the real import** and exits with the
  same code. It said "would import" for a member the real run failed.
- **Scratch left by a killed `nova import` is removed by the next one.** A running import is not
  touched.
