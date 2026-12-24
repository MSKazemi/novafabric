---
section: Fixed
---

- **`nova assure-baseline` no longer pins or verifies an empty directory** (experimental). `pin`
  exits `2` for a directory without `capsule.yaml`, and `verify` reports such a directory as a
  mismatch. This is a behaviour change.
